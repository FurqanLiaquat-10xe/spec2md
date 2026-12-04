import json
import threading
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from spec2md import analysis, cli, deterministic, diagrams as D, ingest, llm
from spec2md.render import normalise_wave

FX = Path(__file__).parent / "fixtures"
PDF = FX / "pbc_spec.pdf"
MOCK = json.loads((FX / "pbc_mock.json").read_text(encoding="utf-8"))
DAY = json.dumps({"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "You exceeded your current quota",
                            "details": [{"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}]}})
MINUTE = json.dumps({"error": {"code": 429, "message": "Quota exceeded ... Please retry in 1.5s.",
                               "details": [{"violations": [{"quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"}]}]}})


# --------------------------------------------------------------------------- rate limits
@pytest.mark.parametrize("code,body,ra,kind", [
    (429, DAY, None, "day"), (429, MINUTE, None, "minute"),
    (429, '{"error":{"code":"insufficient_quota"}}', None, "credit"),
    (429, '{"error":{"message":"Resource has been exhausted (e.g. check quota)."}}', None, "busy"),
    (503, '{"error":{"message":"The model is overloaded."}}', None, "busy"),
    (429, "{}", "7", "minute")])
def test_classify(code, body, ra, kind):
    assert llm.classify(code, body, ra)[0] == kind


def test_classify_reads_retry_delay():
    assert llm.classify(429, MINUTE, None)[1] == 1.5
    assert llm.classify(429, '{"retryDelay": "12s"}', None)[1] == 12


def test_bigger_chunks_for_big_context_models():
    assert llm.default_chunk("gemini") == 12000 and llm.default_chunk("claude") == 8000 and llm.default_chunk("groq") == 3000


def _server(behaviour):
    class H(BaseHTTPRequestHandler):
        def _send(self, code, body, headers=None):
            data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
            self.send_response(code)
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._send(200, {"data": [{"id": "gemini-3.8-flash"}, {"id": "gemini-3.8-flash-lite"}, {"id": "gemini-3.8-pro"}]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            code, payload, hdr = behaviour(body)
            if code == 200:
                user = body["messages"][1]["content"]
                content = next((json.dumps(r["reply"]) for r in MOCK if r["match"] in user), "{}")
                payload = {"choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                           "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
            self._send(code, payload, hdr)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_daily_quota_switches_to_flash_lite(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    srv = _server(lambda b: (429, DAY, None) if b["model"] == "gemini-3.8-flash" else (200, None, None))
    try:
        out = tmp_path / "g"
        assert cli.main(["convert", str(PDF), "-o", str(out), "-p", "gemini", "--base-url", f"http://127.0.0.1:{srv.server_port}/v1"]) == 0
        run = json.loads((out / ".spec2md" / "run.json").read_text(encoding="utf-8"))
        assert run["model"] == "gemini-3.8-flash-lite" and run["usage"]["calls"] == 4
        md = (out / "SPEC_GUIDE.md").read_text(encoding="utf-8")
        assert "daily quota used up for gemini-3.8-flash; switching to gemini-3.8-flash-lite" in md
    finally:
        srv.shutdown()


def test_overloaded_server_switches_model(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    srv = _server(lambda b: (503, '{"error":"overloaded"}', {"Retry-After": "0"}) if b["model"] == "gemini-3.8-flash" else (200, None, None))
    try:
        out = tmp_path / "g"
        assert cli.main(["convert", str(PDF), "-o", str(out), "-p", "gemini", "--base-url", f"http://127.0.0.1:{srv.server_port}/v1"]) == 0
        assert json.loads((out / ".spec2md" / "run.json").read_text(encoding="utf-8"))["model"] == "gemini-3.8-flash-lite"
    finally:
        srv.shutdown()


def test_quota_exhausted_gives_partial_guide_then_resume(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    state = {"ok_calls": 0, "open": False}

    def one_then_dry(b):  # first request succeeds, then every model's daily quota is gone
        if state["open"] or state["ok_calls"] == 0:
            state["ok_calls"] += 1
            return 200, None, None
        return 429, DAY, None
    srv = _server(one_then_dry)
    try:
        out = tmp_path / "g"
        args = ["convert", str(PDF), "-o", str(out), "-p", "gemini", "-m", "gemini-3.8-flash",
                "--base-url", f"http://127.0.0.1:{srv.server_port}/v1"]
        assert cli.main(args) == 0
        md = (out / "SPEC_GUIDE.md").read_text(encoding="utf-8")
        assert "**Incomplete:**" in md
        state["open"] = True  # quota reset
        assert cli.main(args) == 0
        run = json.loads((out / ".spec2md" / "run.json").read_text(encoding="utf-8"))["usage"]
        assert run["cache_hits"] == 1 and run["calls"] == 3  # finished chunk reused; the rest and the final check sent now
        assert "**Incomplete:**" not in (out / "SPEC_GUIDE.md").read_text(encoding="utf-8")
    finally:
        srv.shutdown()


# --------------------------------------------------------------------------- hidden information
@pytest.fixture()
def analysed():
    doc = ingest.load(PDF, "basic")
    facts = deterministic.extract(doc)
    facts.update({"fsm": [], "blocks": [], "issues": []})
    analysis.run(doc, facts)
    return doc, facts


def test_requirements_found(analysed):
    _, f = analysed
    kinds = {r["k"] for r in f["requirements"]}
    assert "MUST" in kinds and "BEHAVIOR" in kinds
    assert any("must not assert dma_req" in r["t"] for r in f["requirements"])


def test_hidden_information_checks(analysed):
    _, f = analysed
    text = " ".join(g["t"] for g in f["gaps"])
    assert "`STATUS.COUNT` is 4 bits (max 15) but the spec allows up to 16 packets" in text
    assert "`in_data` is 32 bits in the table but 64 bits in the text" in text
    assert "`CTRL.FLUSH` is marked W1C" in text
    assert "`in_valid`/`in_ready` handshake" in text and "`dma_req`/`dma_ack` handshake" in text
    assert "How `irq_err` is cleared is not stated" in text
    assert "not decided" in text
    sev = [g["sev"] for g in f["gaps"]]
    assert sev == sorted(sev, key={"high": 0, "medium": 1, "low": 2}.get)


def test_inferred_dependencies_are_clean(analysed):
    _, f = analysed
    pairs = {(r["a"], r["b"]) for r in f["relations"]}
    assert ("CTRL.EN", "in_ready") in pairs
    assert not any(a == "clk" or b == "clk" for a, b in pairs)
    assert ("CTRL", "CTRL.EN") not in pairs and ("STATUS.OVF", "irq_err") not in pairs


def test_parameter_width_without_value_is_flagged():
    doc = ingest.load(PDF, "basic")
    facts = deterministic.extract(doc)
    facts.update({"fsm": [], "blocks": [], "issues": []})
    facts["signals"].append({"n": "REQ_ADDRESS", "dir": "IN", "w": "abits", "clk": "", "rst": "", "d": "", "g": "Other", "s": [0]})
    analysis.run(doc, facts)
    assert any("`REQ_ADDRESS` has width `abits`" in g["t"] and g["cat"] == "parameter" for g in facts["gaps"])


def test_hidden_info_export_and_no_test_plan(tmp_path):
    out = tmp_path / "g"
    assert cli.main(["convert", str(PDF), "-o", str(out)]) == 0
    assert not (out / "testplan.csv").exists() and not (out / "assertions.sv").exists()
    import csv
    rows = list(csv.DictReader((out / "hidden_info.csv").open(encoding="utf-8")))
    assert rows and all(r["Why it matters for verification"] and r["Scenarios to consider"] for r in rows)
    md = (out / "SPEC_GUIDE.md").read_text(encoding="utf-8")
    assert "Test Plan Starter" not in md and "Scenarios to consider" in md


def test_command_provider_shows_program_name_only(tmp_path):
    p = llm.make("command", command='"/opt/tools/claude.exe" -p --model secret-model --token abc123')
    assert p.model == "claude"
    q = llm.make("command", command='claude -p --model other')
    assert p.cache_id != q.cache_id


# --------------------------------------------------------------------------- diagrams
def test_all_diagrams_are_valid_svg_and_rasterise():
    f = json.loads((Path(__file__).parent.parent / "examples" / "pbc" / "facts.json").read_text(encoding="utf-8"))
    scenes = [D.interface_symbol(f["signals"], "PBC"),
              D.architecture(f["blocks"], f["links"], {}, "PBC"),
              D.fsm(f["fsm"][0]), D.fsm({**f["fsm"][0], "reset": ""}),
              D.timing(normalise_wave(f["timing"][0])),
              D.register(f["registers"][0]), D.register({"n": "B", "fields": [{"n": "X", "msb": 7, "lsb": 0, "acc": "RW", "s": []}]}),
              D.dependencies([{"id": f"n{i}", "label": f"n{i}", "kind": "input" if i % 2 else "output"} for i in range(50)],
                             [{"a": f"n{i}", "b": f"n{i + 1}", "rel": "sets"} for i in range(49)])]
    for sc in scenes:
        ET.fromstring(sc.to_svg())
        img = sc.to_image()
        assert img.width > 100 and img.height > 100


def _segments_cross_box(pts, box, margin=2):
    x0, y0, w, h = box
    for (ax, ay), (bx, by) in zip(pts, pts[1:]):
        if ax == bx and x0 + margin < ax < x0 + w - margin and min(ay, by) < y0 + h - margin and max(ay, by) > y0 + margin:
            return True
        if ay == by and y0 + margin < ay < y0 + h - margin and min(ax, bx) < x0 + w - margin and max(ax, bx) > x0 + margin:
            return True
    return False


def test_busy_architecture_stays_readable():
    blocks = [{"n": n, "d": ""} for n in ["Bus", "Decoder", "Arbiter", "Core", "Regs", "DMA", "Mem", "IRQ", "Debugger"]]
    L = [("Host", "Bus"), ("Bus", "Decoder"), ("Decoder", "Arbiter"), ("Arbiter", "Core"), ("Core", "Regs"), ("Core", "DMA"),
         ("DMA", "Mem"), ("Mem", "SRAM"), ("Core", "IRQ"), ("IRQ", "Host"), ("Regs", "Bus"), ("Mem", "Core"), ("DMA", "IRQ"),
         ("Decoder", "Regs"), ("Arbiter", "DMA"), ("JTAG", "Debugger"), ("Core", "Debugger"), ("Bus", "Decoder")]
    L += [("Debugger", b) for b in ["Bus", "Decoder", "Arbiter", "Core", "Regs", "DMA", "Mem", "IRQ"]]
    links = [{"f": f, "t": t, "l": f"{f}-{t} link", "k": "data"} for f, t in L]
    assert len(links) == 26
    sc = D.architecture(blocks, links, {}, "busy")
    ET.fromstring(sc.to_svg())
    m = sc.meta
    assert m["badges"] == len(m["edges"]) == 25            # the duplicate Bus->Decoder link was merged
    cols = {round(b[0]) for b in m["boxes"].values()}
    assert len(cols) >= 6                                    # loops did not collapse everything into one column
    for e in m["edges"]:
        for n, box in m["boxes"].items():
            if n not in (e["f"], e["t"]):
                assert not _segments_cross_box(m["routes"][e["idx"]], box), (e["f"], e["t"], n)


# --------------------------------------------------------------------------- v0.5: insights
def _mock_run(tmp_path):
    out = tmp_path / "g"
    assert cli.main(["convert", str(PDF), "-o", str(out), "-p", "mock", "--mock", str(FX / "pbc_mock.json")]) == 0
    return out


def test_impact_walkthrough_and_scenarios(tmp_path):
    out = _mock_run(tmp_path)
    md = (out / "SPEC_GUIDE.md").read_text(encoding="utf-8")
    assert "| `CTRL.EN` | `in_ready` | CTRL.EN \u2014enables\u2192 in_ready |" in md
    assert "| `irq_err` | `ERROR`, `buffer overflow`, `WRITE` |" in md          # upstream causes
    assert "| `in_valid` | `in_ready`, `WAIT_DATA` |" in md                      # no runaway chains through transitions
    assert "| 3 | `WRITE` | \u2192 `DONE` when in_last high | `in_last` | `CTRL.EN`, `STATUS.OVF` |" in md
    import csv
    sc = list(csv.DictReader((out / "scenarios.csv").open(encoding="utf-8")))
    kinds = {r["Kind"] for r in sc}
    assert {"Configuration change during operation", "Unexpected input in a state", "Competing events in one cycle",
            "Error condition", "Transition coverage", "Register access", "Hardware/software race", "Boundary", "Reset",
            "Handshake stress"} <= kinds
    assert any("Fill to 15, 16 and 17 packets" in r["Scenario"] and "STATUS.COUNT" in r["Scenario"] for r in sc)
    assert not any("CTRL.FLUSH" in r["Scenario"] for r in sc if r["Kind"] == "Hardware/software race")


def test_new_checks(tmp_path):
    out = _mock_run(tmp_path)
    f = json.loads((out / "facts.json").read_text(encoding="utf-8"))
    t = " ".join(g["t"] for g in f["gaps"])
    assert "When a write to `CTRL.EN` takes effect on `in_ready` is not stated" in t
    assert "`STATUS.COUNT` is a counter; whether it wraps or saturates" in t
    assert "`STATUS.OVF` is a counter" not in t
    assert "No mask or enable is described for `irq_err`" in t


def test_answers_survive_rerun(tmp_path):
    import csv
    out = _mock_run(tmp_path)
    p = out / "hidden_info.csv"
    rows = list(csv.DictReader(p.open(encoding="utf-8")))
    row = next(r for r in rows if "4 bits (max 15)" in r["Finding"])
    row["Answer"], row["Status"] = "Widened to [4:0] in rev 1.3", "resolved"
    with p.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    out = _mock_run(tmp_path)
    md = (out / "SPEC_GUIDE.md").read_text(encoding="utf-8")
    assert "**Answer (resolved):** Widened to [4:0] in rev 1.3" in md
    again = list(csv.DictReader(p.open(encoding="utf-8")))
    assert any(r["Answer"] == "Widened to [4:0] in rev 1.3" and r["Status"] == "resolved" for r in again)
