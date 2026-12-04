import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from spec2md import cli, deterministic, extract, ingest, llm
from spec2md.render import fsm_mermaid, normalise_wave

FX = Path(__file__).parent / "fixtures"
PDF = FX / "pbc_spec.pdf"
MOCK = FX / "pbc_mock.json"


@pytest.fixture(scope="session", autouse=True)
def fixture_pdf():
    if not PDF.exists():
        from make_fixture import build
        build(PDF)


@pytest.fixture()
def doc():
    return ingest.load(PDF, "basic")


def test_ingest_strips_boilerplate_and_finds_sections(doc):
    texts = " ".join(l.text for l in doc.lines)
    assert "Company Confidential" not in texts
    assert doc.pages == 3
    titles = [s.title for s in doc.sections]
    assert "Ingress State Machine" in titles and "Registers" in titles


def test_signal_table_stitched_across_pages(doc):
    det = deterministic.extract(doc)
    names = [s["n"] for s in det["signals"]]
    assert names == ["clk", "rst_n", "in_valid", "in_ready", "in_data", "in_last", "dma_req", "dma_ack", "irq_err"]
    in_data = next(s for s in det["signals"] if s["n"] == "in_data")
    assert in_data["w"] == "32" and in_data["dir"] == "IN"
    assert next(s for s in det["signals"] if s["n"] == "in_last")["s"][0] in {l.id for l in doc.lines if l.page == 2}


def test_registers_and_fields_are_separate(doc):
    det = deterministic.extract(doc)
    regs = {r["n"]: r for r in det["registers"]}
    assert regs["CTRL"]["off"] == "0x00" and regs["STATUS"]["off"] == "0x04"
    assert {f["n"] for f in regs["CTRL"]["fields"]} == {"EN", "FLUSH", "RSVD"}
    assert {f["n"] for f in regs["STATUS"]["fields"]} == {"COUNT", "OVF"}


def test_glossary_from_text(doc):
    det = deterministic.extract(doc)
    gl = {g["term"]: g["meaning"] for g in det["glossary"]}
    assert gl["DMA"] == "Direct Memory Access" and gl["PBC"] == "Packet Buffer Controller"


def test_plan_skips_handled_tables_and_boilerplate_sections(doc):
    det = deterministic.extract(doc)
    pl = extract.plan(doc, det["table_kinds"], need_signals=False)
    sent = "\n".join(c.text for c in pl.chunks)
    assert "in_valid | input" not in sent           # signal table rows never sent
    assert "warranty" not in sent                    # legal section skipped
    assert "already extracted" in sent
    assert sum(c.tokens for c in pl.chunks) < sum(llm.est_tokens(l.text) for l in doc.lines)


def test_budget_is_respected(doc):
    det = deterministic.extract(doc)
    pl = extract.plan(doc, det["table_kinds"], need_signals=False, budget=600)
    assert pl.total_tokens <= 600 and pl.skipped


def test_verifier_drops_ungrounded_items(doc):
    det = deterministic.extract(doc)
    pl = extract.plan(doc, det["table_kinds"], need_signals=False)
    out = extract.run(doc, det, llm.make("mock", mock=str(MOCK)), pl, log=lambda *a: None)
    assert not any("1 GB" in c["t"] for c in out["constraints"])   # cited line 999 does not exist
    assert "Scheduler" not in [b["n"] for b in out["blocks"]]       # not in the excerpt
    assert out["dropped"] >= 1
    f = out["fsm"][0]
    assert f["reset"] == "IDLE" and len(f["tr"]) == 5


def test_mermaid_and_wavedrom_are_sanitised():
    code = fsm_mermaid({"states": [{"n": "A:1"}, {"n": "2nd state"}], "reset": "A:1",
                        "tr": [{"f": "A:1", "t": "2nd state", "c": 'x|y "z"'}]})
    assert "A_1 --> n_2nd_state : x y z" in code
    wd = normalise_wave({"name": "t", "sig": [{"n": "clk", "w": "p..."}, {"n": "d", "w": "x=!=", "data": ["a"]}]})
    assert [s["wave"] for s in wd["signal"]] == ["p...", "x==."]
    assert wd["signal"][1]["data"] == ["a", "?"]


def test_parse_json_tolerates_fences_and_thinking():
    assert llm.parse_json('<think>hmm</think>```json\n{"a": [1,2,],}\n```') == {"a": [1, 2]}
    assert llm.parse_json('Sure! {"a": "x}y"} done') == {"a": "x}y"}


def test_cli_end_to_end_with_mock_and_cache(tmp_path):
    out = tmp_path / "g"
    args = ["convert", str(PDF), "-o", str(out), "--provider", "mock", "--mock", str(MOCK), "--animate"]
    assert cli.main(args) == 0
    md = (out / "SPEC_GUIDE.md").read_text(encoding="utf-8")
    for needle in ("stateDiagram-v2", "Ingress FSM", "Is in_data 32 or 64 bits", "CTRL", "Direct Memory Access",
                   "assets/animations/fsm-Ingress_FSM.gif", "assets/diagrams/timing-1.svg", "assets/diagrams/interface.svg",
                   "assets/animations/transaction-flow.gif", "hidden_info.csv", "Hidden Information"):
        assert needle in md, needle
    assert (out / "assets" / "animations" / "fsm-Ingress_FSM.gif").stat().st_size < 1_000_000
    run1 = json.loads((out / ".spec2md" / "run.json").read_text(encoding="utf-8"))["usage"]
    assert run1["calls"] == 4  # 2 chunks + 1 cross-check + 1 final check
    cli.main(args)  # second run: everything from cache
    run2 = json.loads((out / ".spec2md" / "run.json").read_text(encoding="utf-8"))["usage"]
    assert run2["calls"] == 0 and run2["cache_hits"] == 4


def test_no_model_run(tmp_path):
    out = tmp_path / "g"
    assert cli.main(["convert", str(PDF), "-o", str(out)]) == 0
    md = (out / "SPEC_GUIDE.md").read_text(encoding="utf-8")
    assert "in_data" in md and "tokens in/out: 0/0" in md


def test_openai_compatible_http_path(tmp_path):
    reply = json.loads(MOCK.read_text(encoding="utf-8"))

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            user = body["messages"][1]["content"]
            content = next((json.dumps(r["reply"]) for r in reply if r["match"] in user), "{}")
            data = json.dumps({"choices": [{"message": {"content": content}}],
                               "usage": {"prompt_tokens": 100, "completion_tokens": 50}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        out = tmp_path / "g"
        assert cli.main(["convert", str(PDF), "-o", str(out), "--provider", "openai", "--model", "test",
                         "--base-url", f"http://127.0.0.1:{srv.server_port}/v1"]) == 0
        usage = json.loads((out / ".spec2md" / "run.json").read_text(encoding="utf-8"))["usage"]
        assert usage == {"calls": 4, "cache_hits": 0, "tokens_in": 400, "tokens_out": 200, "estimated": False}
        assert "Ingress FSM" in (out / "SPEC_GUIDE.md").read_text(encoding="utf-8")
    finally:
        srv.shutdown()


@pytest.mark.parametrize("fmt", ["md", "html", "docx"])
def test_other_formats(tmp_path, fmt):
    rows = [["Signal", "Direction", "Width", "Description"], ["clk", "input", "1", "Clock"], ["dout", "output", "[7:0]", "Data"]]
    p = tmp_path / f"s.{fmt}"
    if fmt == "md":
        p.write_text("# Tiny Spec\n\n## 1 Interfaces\n\n| " + " |\n| ".join(" | ".join(r) for r in rows) + " |\n", encoding="utf-8")
    elif fmt == "html":
        trs = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
        p.write_text(f"<html><title>Tiny Spec</title><body><h1>Tiny Spec</h1><h2>1 Interfaces</h2><table>{trs}</table></body></html>", encoding="utf-8")
    else:
        import docx
        d = docx.Document()
        d.add_heading("Tiny Spec", 1)
        d.add_heading("1 Interfaces", 2)
        t = d.add_table(rows=len(rows), cols=4)
        for i, r in enumerate(rows):
            for j, c in enumerate(r):
                t.cell(i, j).text = c
        d.save(p)
    doc = ingest.load(p, "basic")
    det = deterministic.extract(doc)
    assert [(s["n"], s["dir"], s["w"]) for s in det["signals"]] == [("clk", "IN", "1"), ("dout", "OUT", "8")]
