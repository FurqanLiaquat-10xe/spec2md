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
    for needle in ("stateDiagram-v2", "Ingress FSM", "Is in_data 32 or 64 bits?", "CTRL", "Direct Memory Access",
                   "assets/animations/fsm-Ingress_FSM.gif", "timing-1.png"):
        assert needle in md, needle
    assert (out / "assets" / "animations" / "fsm-Ingress_FSM.gif").stat().st_size < 1_000_000
    run1 = json.loads((out / ".spec2md" / "run.json").read_text(encoding="utf-8"))["usage"]
    assert run1["calls"] == 2
    cli.main(args)  # second run: everything from cache
    run2 = json.loads((out / ".spec2md" / "run.json").read_text(encoding="utf-8"))["usage"]
    assert run2["calls"] == 0 and run2["cache_hits"] == 2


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
        assert usage == {"calls": 2, "cache_hits": 0, "tokens_in": 200, "tokens_out": 100, "estimated": False}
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


def test_clean_strips_nul_and_pua_glyphs():
    from spec2md.ir import clean
    assert clean("Debug Module (\x00dmstatus)") == "Debug Module (dmstatus)"
    assert clean("\uf044") == ""
    assert clean("\uf071 Note") == "Note"


def test_bitless_field_tables_toc_glossary_and_unnumbered_labels(tmp_path):
    md = tmp_path / "r.md"
    md.write_text(
        "# Demo Spec\n\n"
        "## Table of Contents\n\n"
        "Chapter 1. Debug Module (DM) . . . . . . . . . . . . . . 1\n\n"
        "## Chapter 1. Introduction\n\n"
        "The Debug Module (DM) manages hart state.\n\n"
        "## 3.14 Registers\n\n"
        "| Address | Name | Section |\n"
        "|---|---|---|\n"
        "| 0x11 | Debug Module Status (dmstatus) | 3.14.1 |\n\n"
        "## 3.14.1 Debug Module Status (dmstatus, at 0x11)\n\n"
        "| Field | Description | Access | Reset |\n"
        "|---|---|---|---|\n"
        "| version | Debug version | R | 3 |\n"
        "| halted | Hart is halted | R | 0 |\n",
        encoding="utf-8",
    )
    out = tmp_path / "g"
    assert cli.main(["convert", str(md), "-o", str(out)]) == 0
    facts = json.loads((out / "facts.json").read_text(encoding="utf-8"))
    regs = {r["n"]: r for r in facts["registers"]}
    assert "Debug Module Status (dmstatus)" in regs
    assert [f["n"] for f in regs["Debug Module Status (dmstatus)"]["fields"]] == ["version", "halted"]
    gl = {g["term"]: g for g in facts["glossary"]}
    assert gl["DM"]["meaning"] == "Debug Module"
    guide = (out / "SPEC_GUIDE.md").read_text(encoding="utf-8")
    assert "Table of Contents" not in guide.split("## 3. Design Intent")[0]
    assert "Chapter 1. Introduction Chapter 1. Introduction" not in guide
    assert "| - | `version` | R | `3` |" in guide


def test_pdf_numbered_list_not_promoted_to_headings(tmp_path):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate

    ss = getSampleStyleSheet()
    pdf = tmp_path / "list.pdf"
    SimpleDocTemplate(str(pdf), pagesize=A4).build([
        Paragraph("Sample Spec", ss["Title"]),
        Paragraph("1.1 Changes", ss["Heading2"]),
        Paragraph("1. Fix reset ordering in dmcontrol #101", ss["BodyText"]),
        Paragraph("2. Clarify haltreq behavior #102", ss["BodyText"]),
    ])
    doc = ingest.load(pdf, "basic")
    titles = [s.title for s in doc.sections]
    assert "Changes" in titles
    assert not any("Fix reset ordering" in t for t in titles)
    assert any(l.kind == "li" and "Fix reset ordering" in l.text for l in doc.lines)


def test_section_and_page_scoping_and_outline(tmp_path, capsys):
    out = tmp_path / "scoped"
    assert cli.main(["outline", str(PDF), "-o", str(out)]) == 0
    outlined = capsys.readouterr().out
    assert "Ingress State Machine" in outlined and "Registers" in outlined
    assert cli.main(["convert", str(PDF), "-o", str(out), "--section", "6"]) == 0
    facts = json.loads((out / "facts.json").read_text(encoding="utf-8"))
    assert {r["n"] for r in facts["registers"]} == {"CTRL", "STATUS"}
    assert facts["signals"] == []  # section 3 excluded
    guide = (out / "SPEC_GUIDE.md").read_text(encoding="utf-8")
    assert "Scope: sections: 6." in guide
    # Numeric section query must not match unrelated titles containing the same digit
    md = tmp_path / "ch.md"
    md.write_text("# S\n\n## Chapter 3. Debug Module\n\n### 3.1 Intro\n\nText.\n\n## Chapter 5. Other\n\n### 5.1 Data 3\n\nOther.\n", encoding="utf-8")
    d = ingest.load(md, "basic").slice(sections=["3"])
    assert [s.title for s in d.sections[1:]] == ["Chapter 3. Debug Module", "Intro"]


def test_driver_column_layout_bits_and_register_descriptions():
    from spec2md.ir import DocBuilder
    from spec2md.render import iface_mermaid
    b = DocBuilder("x.pdf", "basic")
    b.add_heading("A.3 Interface Signals", None, 1)
    b.add_table([["Signal", "Width", "Source", "Description"], ["REQ_VALID", "1", "DTM", "Request pending"],
                 ["REQ_READY", "1", "DM", "DM can accept"]], 1, "Table 21. Signals")
    b.add_heading("3.14 Debug Module Registers", None, 2)
    b.add_table([["Address", "Name"], ["0x10", "Debug Module Control (dmcontrol)"]], 2)
    b.add_heading("3.14.2 Debug Module Control (dmcontrol, at 0x10)", None, 2)
    b.add_text("This register controls the overall Debug Module. More text.", 2)
    # Register diagram flattened by the PDF: names, then a row starting with their widths (MSB first).
    for t in ["31 30 29 16", "haltreq | 0 | hartsello", "1 13 10 15 0", "hartselhi | ndmreset | dmactive", "6 1 1",
              "3.14. Debug Module Registers | Page 31"]:
        b.add_text(t, 2)
    b.add_table([["Field", "Description", "Access", "Reset"], ["haltreq", "Halt.", "WARZ", "-"],
                 ["hartsello", "Low bits.", "WARL", "0"], ["dmactive", "Active.", "R/W", "0"]], 2)
    f = deterministic.extract(b.finish())
    assert {s["n"]: s["dir"] for s in f["signals"]} == {"REQ_VALID": "DTM→DM", "REQ_READY": "DM→DTM"}
    reg = next(r for r in f["registers"] if "dmcontrol" in r["n"])
    assert reg["d"] == "This register controls the overall Debug Module."
    assert {x["n"]: (x["msb"], x["lsb"]) for x in reg["fields"]} == {"haltreq": (31, 31), "hartsello": (17, 8), "dmactive": (0, 0)}
    m = iface_mermaid(f["signals"])
    assert 'DTM -->|"REQ_VALID"| DM' in m and 'DM -->|"REQ_READY"| DTM' in m


def test_block_aliases_merge_and_registers_are_not_blocks():
    f = {"registers": [{"n": "Debug Module Control (dmcontrol)"}, {"n": "Configuration Structure Pointer 0 (confstrptr0)"}],
         "blocks": [{"n": "Debug Module (DM)"}, {"n": "DM"}, {"n": "DMI bus"}, {"n": "Debug Module Interface (DMI)"},
                    {"n": "dmcontrol"}, {"n": "Harts"}, {"n": "Hart"}, {"n": "data registers"}],
         "links": [{"f": "DMI bus", "t": "DM", "l": "x"}, {"f": "DM", "t": "Hart", "l": "halt"},
                   {"f": "Debugger", "t": "dmcontrol", "l": "w"}, {"f": "confstrptr0-3", "t": "Hart", "l": "c"},
                   {"f": "DM", "t": "Debug Module (DM)", "l": "self"}]}
    extract._merge_blocks(f)
    assert [b["n"] for b in f["blocks"]] == ["Debug Module (DM)", "DMI bus", "Harts"]
    assert [(l["f"], l["t"]) for l in f["links"]] == [("DMI bus", "Debug Module (DM)"), ("Debug Module (DM)", "Harts")]


def test_fsm_followup_pass_and_initials_alias(tmp_path):
    from spec2md.ir import DocBuilder
    f = {"registers": [], "blocks": [{"n": "Debug Module Interface"}, {"n": "DMI bus"}], "links": []}
    extract._merge_blocks(f)
    assert [b["n"] for b in f["blocks"]] == ["Debug Module Interface"]

    b = DocBuilder("x.md", "basic")
    b.add_heading("1 Engine States", None, 1)
    b.add_text("The engine state machine has state IDLE and state BUSY. IDLE is the reset state. "
               "IDLE goes to BUSY when start is written.", 1)                       # line 1
    b.add_heading("2 Completion", None, 1)
    b.add_text("When the job finishes the engine leaves BUSY and returns to IDLE.", 1)  # line 3
    doc = b.finish()
    rules = [{"match": 'FSM "Engine"', "reply": {"fsm": [{"name": "Engine", "states": [{"n": "BUSY", "s": [3]}, {"n": "IDLE", "s": [3]}],
                                                          "tr": [{"f": "BUSY", "t": "IDLE", "c": "job finishes", "s": [3]}]}]}},
             {"match": "IDLE is the reset state", "reply": {"fsm": [{"name": "Engine", "reset": "IDLE", "s": [1],
                 "states": [{"n": "IDLE", "s": [1]}, {"n": "BUSY", "s": [1]}],
                 "tr": [{"f": "IDLE", "t": "BUSY", "c": "start", "s": [1]}]}]}}]
    (tmp_path / "m.json").write_text(json.dumps(rules), encoding="utf-8")
    # Section 2 never says "state", so the planner would not ask it for FSMs; the follow-up pass must.
    pl = extract.Plan(chunks=[extract.Chunk([1], [1], "[1] " + doc.lines[1].text, {"fsm"}, 9.0, 40),
                              extract.Chunk([2], [3], "[3] " + doc.lines[3].text, {"unhappy"}, 1.0, 20)])
    out = extract.run(doc, {}, llm.make("mock", "", "", "", "", str(tmp_path / "m.json")), pl, log=lambda *a: None)
    fsm = extract.merge({"signals": [], "registers": []}, out)["fsm"]
    assert len(fsm) == 1 and {(t["f"], t["t"]) for t in fsm[0]["tr"]} == {("IDLE", "BUSY"), ("BUSY", "IDLE")}
