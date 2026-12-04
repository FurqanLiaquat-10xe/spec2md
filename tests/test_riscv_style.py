"""Spec layouts seen in the RISC-V Debug spec: driver columns, bitless field tables, chapter scoping,
block aliases, and FSM transitions described in sections that never say "state"."""
import json

from spec2md import deterministic, extract
from spec2md.ir import DocBuilder


def _doc():
    b = DocBuilder("x.pdf", "basic")
    b.add_heading("Chapter 3. Debug Module (DM)", 1, 1)
    b.add_heading("3.14 Debug Module Registers", None, 2)
    b.add_table([["Address", "Name"], ["0x10", "Debug Module Control (dmcontrol)"]], 2)
    b.add_heading("3.14.2 Debug Module Control (dmcontrol, at 0x10)", None, 2)
    b.add_text("This register controls the overall Debug Module. More text.", 2)
    # Register diagram flattened by the PDF: names, then a row starting with their widths (MSB first).
    for t in ["31 30 29 16", "haltreq | 0 | hartsello", "1 13 10 15 0", "hartselhi | ndmreset | dmactive", "6 1 1"]:
        b.add_text(t, 2)
    b.add_table([["Field", "Description", "Access", "Reset"], ["haltreq", "Halt.", "WARZ", "-"],
                 ["hartsello", "Low bits.", "WARL", "0"], ["dmactive", "Active.", "R/W", "0"]], 2)
    b.add_heading("4.1 Other chapter", None, 3)
    b.add_text("Not part of chapter 3.", 3)
    b.add_heading("A.3 Debug Module Interface Signals", None, 4)
    b.add_table([["Signal", "Width", "Source", "Description"], ["REQ_VALID", "1", "DTM", "Request pending"],
                 ["REQ_READY", "1", "DM", "DM can accept"]], 4, "Table 21. Signals")
    return b.finish()


def test_slice_driver_column_bitless_fields_and_register_descriptions():
    doc = _doc().slice(["3", "A.3"])
    assert "Not part of chapter 3." not in [l.text for l in doc.lines]
    assert all(doc.line(i) is not None for t in doc.tables for i in t.line_ids)  # IDs renumbered consistently
    f = deterministic.extract(doc)
    # Source column DTM/DM: the text is about the DM, so DTM-driven signals are its inputs.
    assert {s["n"]: s["dir"] for s in f["signals"]} == {"REQ_VALID": "IN", "REQ_READY": "OUT"}
    assert f["signals"][0]["d"] == "Request pending (driven by DTM)"
    reg = next(r for r in f["registers"] if "dmcontrol" in r["n"])
    assert reg["d"] == "This register controls the overall Debug Module."
    assert {x["n"]: (x["msb"], x["lsb"]) for x in reg["fields"]} == {"haltreq": (31, 31), "hartsello": (17, 8), "dmactive": (0, 0)}


def test_block_aliases_merge_and_registers_are_not_blocks():
    f = {"registers": [{"n": "Debug Module Control (dmcontrol)"}, {"n": "Configuration Structure Pointer 0 (confstrptr0)"}],
         "blocks": [{"n": "Debug Module (DM)"}, {"n": "DM"}, {"n": "DMI bus"}, {"n": "Debug Module Interface"},
                    {"n": "dmcontrol"}, {"n": "Harts"}, {"n": "Hart"}, {"n": "data registers"},
                    {"n": "Debug Transport Module"}, {"n": "DTM"}],
         "links": [{"f": "DMI bus", "t": "DM", "l": "x"}, {"f": "DM", "t": "Hart", "l": "halt"},
                   {"f": "Debugger", "t": "dmcontrol", "l": "w"}, {"f": "confstrptr0-3", "t": "Hart", "l": "c"},
                   {"f": "DM", "t": "Debug Module (DM)", "l": "self"}],
         "ports": [{"b": "DM", "sig": []}], "flow": ["Debug Module Interface", "DM", "Hart"]}
    extract._merge_blocks(f)
    assert [b["n"] for b in f["blocks"]] == ["Debug Module (DM)", "DMI bus", "Harts", "Debug Transport Module"]
    assert [(l["f"], l["t"]) for l in f["links"]] == [("DMI bus", "Debug Module (DM)"), ("Debug Module (DM)", "Harts")]
    assert f["ports"][0]["b"] == "Debug Module (DM)" and f["flow"] == ["DMI bus", "Debug Module (DM)", "Harts"]
    g = {"blocks": [{"n": "G-stage address translation"}, {"n": "VS-stage address translation"}],
         "links": [{"f": "VS-stage translation", "t": "G-stage translation", "l": "gpa"}]}
    extract._merge_blocks(g)
    assert [(l["f"], l["t"]) for l in g["links"]] == [("VS-stage address translation", "G-stage address translation")]


class _Fake:
    name, model, enabled = "fake", "fake", True

    def __init__(self):
        self.prompts = []

    def ask(self, system, user, max_out, tag=""):
        self.prompts.append(user)
        if '"fsm"' not in user:
            return "{}"
        if "has states" in user:  # the follow-up pass: resume transition from a "Run Control" section
            return json.dumps({"fsm": [{"name": "Hart states", "states": [{"n": "halted", "s": [3]}, {"n": "running", "s": [3]}],
                                        "tr": [{"f": "halted", "t": "running", "c": "resumereq", "s": [3]}]}]})
        return json.dumps({"fsm": [{"name": "Hart state", "reset": "running",
                                    "states": [{"n": "running", "s": [1]}, {"n": "halted", "s": [1]}],
                                    "tr": [{"f": "running", "t": "halted", "c": "haltreq", "s": [1]}]}]})


def test_fsm_followup_pass_finds_transitions_outside_fsm_chunks():
    b = DocBuilder("x.pdf", "basic")
    b.add_heading("3.4 Hart States", None, 1)
    b.add_text("Each hart is in the running state or the halted state; haltreq moves running to halted.", 1)
    b.add_heading("3.5 Run Control", None, 1)
    b.add_text("Writing resumereq makes a halted hart running again.", 1)
    doc = b.finish()
    pl = extract.Plan(chunks=[extract.Chunk([1], [1], "[1] " + doc.lines[1].text, {"fsm"}, 9.0, 40),
                              extract.Chunk([2], [3], "[3] " + doc.lines[3].text, {"unhappy"}, 1.0, 20)])
    p = _Fake()
    f = extract.merge({"signals": [], "registers": [], "glossary": []}, extract.run(doc, {}, p, pl, log=lambda *a: None))
    assert len(p.prompts) == 3 and "has states" in p.prompts[2] and '"issues"' not in p.prompts[2]  # 2 chunks + 1 follow-up
    (m,) = f["fsm"]  # "Hart states" folds into "Hart state"
    assert {(t["f"], t["t"]) for t in m["tr"]} == {("running", "halted"), ("halted", "running")}
    m["tr"].append({"f": "running", "t": "halted", "c": "ebreak", "s": [1]})
    (m,) = extract.merge({"signals": []}, {"fsm": [m]})["fsm"]
    assert len(m["tr"]) == 2 and m["tr"][0]["c"] == "haltreq" and m["tr"][0]["alt"] == ["ebreak"]  # one edge per state pair
    # No reset state and a dead-end first state: the drawing must still spread states over columns.
    from spec2md import diagrams as D
    m = {**m, "reset": "", "states": [{"n": "nonexistent", "s": []}] + m["states"], "path": ["running", "halted"]}
    assert D.fsm(m).w > 560 and not D.is_error_state({"n": "halted"})


def test_register_figure_rows_bit_grid_and_widths():
    from spec2md.ingest import _cells, _grid_fields
    w = lambda t, x, top=0: {"text": t, "x0": x - 4, "x1": x + 4, "top": top}  # noqa: E731
    # hstatus row: one number for a 1-bit field, msb and lsb for wider ones; "19 18" alone is ambiguous,
    # the name's position on the 31-pt bit grid decides (WPRI = 19:18, not WPRI 19 + VGEIN 18:16).
    grid = lambda b: 66 + (31 - b) * 31  # noqa: E731
    nums = [w(str(b), grid(b)) for b in (31, 23, 22, 21, 20, 19, 18, 17, 16)]
    names = [w(n, grid(c)) for n, c in (("WPRI", 27), ("VTSR", 22), ("VTW", 21), ("VTVM", 20), ("WPRI", 18.5), ("VGEIN", 16.5))]
    assert _grid_fields(nums, names) == [("WPRI", 31, 23), ("VTSR", 22, 22), ("VTW", 21, 21), ("VTVM", 20, 20),
                                         ("WPRI", 19, 18), ("VGEIN", 17, 16)]
    # Words a normal space apart are one name.
    assert [c["text"] for c in _cells([w("Synchronous", 250), {"text": "Exceptions", "x0": 257, "x1": 300, "top": 0}])] == \
        ["Synchronous Exceptions"]


def test_errors_reported_as_exceptions_need_no_clear_or_recover():
    from spec2md import analysis
    from spec2md.ir import DocBuilder
    b = DocBuilder("x.pdf", "basic")
    b.add_heading("1 Traps", None, 1)
    b.add_text("Accessing a VS CSR from U-mode raises an illegal-instruction exception.", 1)
    doc = b.finish()
    f = {"signals": [], "registers": [], "fsm": [], "blocks": [], "relations": [], "requirements": [], "gaps": [],
         "errors": [{"n": "VS CSR access from U-mode", "kind": "condition", "s": [1], "report": "illegal-instruction exception"},
                    {"n": "FIFO overflow", "kind": "condition", "s": [1], "report": "STATUS.OVF"}]}
    f["index"] = {}
    analysis.gap_checks(doc, f)
    said = [g["t"] for g in f["gaps"] if g.get("cat") == "error"]
    assert not any("VS CSR" in t for t in said) and any("FIFO overflow" in t and "clear" in t for t in said)


def test_relation_endpoints_resolve_to_fields_and_modes_route_to_fsm():
    from spec2md import analysis, insights
    regs = [{"n": "Hypervisor status register (hstatus)", "fields": [{"n": "VTSR", "msb": 22, "lsb": 22, "acc": "", "d": ""}]},
            {"n": "hvip (standard bits 15:0)", "fields": [{"n": "VSEIP", "msb": 10, "lsb": 10, "acc": "", "d": ""}]},
            {"n": "hip (standard bits 15:0)", "fields": [{"n": "VSEIP", "msb": 10, "lsb": 10, "acc": "", "d": ""}]},
            {"n": "Additional machine status (mstatush) register", "fields": [{"n": "MPV", "msb": 7, "lsb": 7, "acc": "", "d": ""}]}]
    f = {"registers": regs, "fsm": [], "errors": []}
    f["entity_kinds"] = {e["key"]: e["kind"] for e in analysis.entities(f).values()}
    rels = analysis.merge_relations([{"a": "hstatus.VTSR=1", "r": "causes", "b": "virtual-instruction exception"},
                                     {"a": "hvip.VSEIP", "r": "sets", "b": "hip.VSEIP"},
                                     {"a": "external interrupt", "r": "sets", "b": "hip.VSEIP"},
                                     {"a": "MRET", "r": "clears", "b": "mstatus/mstatush.MPV"}], [], f)
    vtsr, hvip, hip = "Hypervisor status register (hstatus).VTSR", "hvip (standard bits 15:0).VSEIP", "hip (standard bits 15:0).VSEIP"
    assert [(r["a"], r["b"]) for r in rels] == [(vtsr, "virtual-instruction exception"), (hvip, hip), ("external interrupt", hip),
                                                ("MRET", "Additional machine status (mstatush) register.MPV")]
    assert rels[0]["when"] == "hstatus.VTSR=1"
    k = f["entity_kinds"]
    assert (k[vtsr], k[hvip], k[hip], k["virtual-instruction exception"], k["MRET"]) == ("control", "control", "status", "error", "event")
    f["relations"] = rels
    g = insights.build_graph(f)
    assert len(g["edges"]) == 4
    kinds = {s["kind"] for s in insights.scenarios(f, g, [])}
    assert {"Configuration change during operation", "Hardware/software race"} <= kinds
    # Privilege modes switched by traps are routed to the FSM schema although the text never says "state".
    text = "A trap into HS-mode clears V. SRET returns to VS-mode or VU-mode; MRET returns to U-mode or HS-mode from M-mode."
    assert extract._score(text, "Trap Return")["fsm"] > 3 and extract._score("Nothing here.", "x")["fsm"] == 0
    # "M-mode" and "M" are one state; two FSMs over the same modes fold into one, and a loop becomes the main path.
    a = {"name": "Privilege modes", "reset": "", "s": [1], "states": [{"n": x, "s": [1]} for x in ("M-mode", "HS-mode", "VS-mode")],
         "tr": [{"f": "VS-mode", "t": "HS-mode", "c": "trap", "s": [1]}]}
    b = {"name": "Trap return", "reset": "", "s": [2], "states": [{"n": x, "s": [2]} for x in ("M", "HS", "VS")],
         "tr": [{"f": "M", "t": "HS", "c": "MRET", "s": [2]}, {"f": "HS", "t": "VS", "c": "SRET", "s": [2]},
                {"f": "HS", "t": "M", "c": "trap", "s": [2]}]}
    (m,) = extract.merge({"signals": []}, {"fsm": [a, b]})["fsm"]
    assert [s["n"] for s in m["states"]] == ["M-mode", "HS-mode", "VS-mode"] and len(m["tr"]) == 4
    assert m["path"] == ["HS-mode", "VS-mode", "HS-mode"]
    # A dense FSM is drawn as one small figure per event, a crowded event split by its shared target or source.
    from spec2md import diagrams as D
    st = ["M", "HS", "U", "VS", "VU"]
    dense = {"name": "Modes", "reset": "", "s": [], "path": ["HS", "VS", "HS"], "states": [{"n": x, "s": []} for x in st],
             "tr": [{"f": x, "t": "M", "c": "trap not delegated"} for x in st] + [{"f": x, "t": "HS", "c": "trap delegated"} for x in st[2:]]
                   + [{"f": "HS", "t": x, "c": "SRET with SPP"} for x in ("U", "VS", "VU")]}
    assert [p["name"] for p in D.split_fsm(dense)] == ["Modes: trap into M", "Modes: trap into HS", "Modes: SRET"]
    assert [(t["f"], t["t"]) for t in D.path_only(dense)["tr"]] == [("VS", "HS"), ("HS", "VS")]


def test_scenarios_and_hidden_info_for_any_spec():
    from spec2md import analysis, insights
    m = {"name": "Modes", "reset": "", "s": [1], "path": ["HS", "VS", "HS"], "states": [{"n": x, "s": []} for x in ("M", "HS", "VS")],
         "tr": [{"f": "VS", "t": "HS", "c": "trap delegated", "s": [1]}, {"f": "HS", "t": "M", "c": "trap not delegated", "s": [1]},
                {"f": "VS", "t": "M", "c": "trap not delegated", "s": [1]}, {"f": "HS", "t": "VS", "c": "SRET with SPV=1", "s": [1]},
                {"f": "M", "t": "VS", "c": "SRET with V=0", "s": [1]}, {"f": "VS", "t": "M", "c": "buffer has space", "s": [1]},
                {"f": "HS", "t": "VS", "c": "buffer overflow", "s": [1]}]}
    f = {"fsm": [m], "registers": [], "signals": [], "errors": [], "gaps": [],
         "relations": [{"a": "trap into HS", "r": "sets", "b": "SPV", "s": [1]}, {"a": "trap into M", "r": "sets", "b": "MPV", "s": [1]}],
         "model_prio": [{"hi": "SEI", "lo": "SSI", "t": "", "s": [1]}, {"hi": "SSI", "lo": "STI", "t": "", "s": [1]}]}
    f["entity_kinds"] = {"M": "state", "HS": "state", "VS": "state", "SPV": "status", "MPV": "status"}
    for r in f["relations"]:  # endpoints that are not entities are events
        f["entity_kinds"].setdefault(r["a"], "event")
    g = insights.build_graph(f)
    # SRET leads to VS from HS and M but is not described in VS (a trap in M neither): holes a test plan must ask about.
    # "buffer ..." starts two conditions but never leads to the same state twice: a condition, not an event.
    assert insights.missing_events(m) == [("trap", ["HS", "VS"], ["M"]), ("SRET", ["HS", "M"], ["VS"])]
    # a trap into HS writes SPV, not MPV ("into X" must match the target state)
    assert insights._effects(f, g, m["tr"][0]) == ["sets SPV"] and insights._effects(f, g, m["tr"][1]) == ["sets MPV"]
    sc = insights.scenarios(f, g, [])
    kinds = [x["kind"] for x in sc]
    assert kinds.count("Transition coverage") == 7 and kinds.count("Event in an undescribed state") == 2
    assert any("expect the order SEI > SSI > STI" in x["t"] for x in sc) and kinds.count("Priority") == 1
    assert "one instruction" in " ".join(x["t"] for x in sc)  # no ports or waveforms: instruction-level wording
    # read-first list: severity, then categories that change a test plan; extraction doubts never in it
    gaps = [{"cat": "latency", "sev": "high", "t": "a"}, {"cat": "undecided", "sev": "high", "t": "b"},
            {"cat": "x", "sev": "high", "t": "Table 4 as extracted is truncated"}]
    analysis.enrich(gaps)
    assert [x["t"] for x in insights.must_know(gaps)] == ["b", "a"] and gaps[2]["cat"] == "extraction"


def test_final_check_and_quiz():
    """The final check catches a reversed priority, a quote not in the spec, a fact the model finds wrong and a
    'no rule found' finding the spec does answer; the quiz never asks about a rejected fact and has one right option."""
    from spec2md import insights, verify
    b = DocBuilder("x.pdf", "basic")
    b.add_heading("1 Traps", 1, 1)
    b.add_text("Interrupts destined for HS-mode are handled in the following decreasing priority order: SEI, SSI, STI.", 1)  # 1
    b.add_text("A trap into HS-mode sets hstatus.SPV. SRET sets V from hstatus.SPV.", 1)  # 2
    b.add_text("When VTSR=1, an attempt in VS-mode to execute SRET raises a virtual-instruction exception.", 2)  # 3
    doc = b.finish()
    prio = [{"hi": "SEI", "lo": "SSI", "t": "decreasing priority", "s": [1]}, {"hi": "STI", "lo": "SSI", "t": "priority", "s": [1]}]
    rel = [{"a": "trap into HS-mode", "r": "sets", "b": "hstatus.SPV", "s": [2], "conf": "high", "src": "model"},
           {"a": "SRET", "r": "sets", "b": "V", "s": [2], "conf": "high", "src": "model"},
           {"a": "SRET", "r": "clears", "b": "hstatus.SPV", "s": [2], "conf": "high", "src": "model"}]
    gaps = [{"cat": "fsm", "sev": "medium", "s": [2], "t": "Privilege modes: no rule for `SRET` in `VS-mode` was found (found in `HS-mode`)."},
            {"cat": "undecided", "sev": "high", "s": [2], "t": "The spec says this is not decided: “the trap vector is UNSPECIFIED here”"}]
    facts = {"model_prio": prio, "relations": rel, "gaps": gaps, "fsm": [], "errors": [], "registers": [
        {"n": "hstatus", "s": [2], "fields": [{"n": "A", "msb": 5, "lsb": 3}, {"n": "B", "msb": 4, "lsb": 4}]}]}

    class Judge:  # the model says the third dependency (SRET clears hstatus.SPV) is wrong
        enabled = True
        def ask(self, system, user, max_out, tag=""):
            return json.dumps({"r": [{"c": c, "v": "wrong" if "clears hstatus.SPV" in line else "ok", "why": "spec: SRET sets V"}
                                     for c, line in (l.split(" ", 1) for l in user.split("CLAIMS:\n")[1].splitlines())]})

    fc = verify.run(doc, facts, Judge(), log=lambda *a: None)
    issues = " | ".join(p["issue"] for p in fc["problems"])
    assert prio[1].get("chk") == "wrong" and not prio[0].get("chk")  # STI > SSI is reversed; "destined" is not "STI"
    assert rel[2].get("chk") == "wrong" and fc["wrong"] == 1 and fc["ok"] >= 3
    assert "not in the spec word for word" in issues and "overlap" in issues
    assert gaps[0]["sev"] == "low" and "p.2" in gaps[0]["t"]  # the spec does say what SRET does in VS-mode

    quiz = insights.mcqs(facts)
    assert quiz and not any("clears `hstatus.SPV`" == q["opts"][q["ans"]] for q in quiz)
    for q in quiz:
        right = q["opts"][q["ans"]]
        assert q["opts"].count(right) == 1 and all(right.lower() not in o.lower() for o in q["opts"] if o != right)
