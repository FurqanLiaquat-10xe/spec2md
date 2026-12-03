"""Hidden-information analysis: what a careful reviewer finds between reading a spec and writing a test plan.

Zero-token passes (code):
  requirements   every normative or behavioural sentence, numbered REQ-nnn, with the entities it touches
  index          where every signal / register / field / state / block is mentioned
  relations      dependencies inferred from sentences that mention two entities (low confidence)
  errors         error conditions with detection / reporting / clearing / recovery, and what is missing
  gaps           ~20 checks: priorities, simultaneous events, handshake rules, interrupts, register
                 side effects, reset values, contradictions, undecided text, counter widths, CDC, ...
One optional model pass (small input: a facts summary, not the spec):
  crosscheck     asks for issues that only show up when facts from different sections are combined
"""
from __future__ import annotations

import re
from collections import defaultdict

from .diagrams import CLOCK_RX, ERROR_RX, RESERVED, RESET_RX, is_error_state
from .ir import SpecDoc
from .llm import Provider, parse_json

NUM_WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
             "nine": 9, "ten": 10, "a single": 1, "single": 1}
MUST = re.compile(r"\b(shall|must|is required to|are required to|never|always|cannot|can ?not|must not|shall not|"
                  r"is not allowed|are not allowed|not permitted|prohibited|only (?:when|if|after|before|by))\b", re.I)
SHOULD = re.compile(r"\b(should|recommended)\b", re.I)
MAY = re.compile(r"\b(may|optional(?:ly)?)\b", re.I)
BEHAVIOR = re.compile(r"\b(when|if|after|before|until|while|whenever|once|on the (?:rising|falling) edge|in the next cycle|"
                      r"\d+ cycles?|one cycle|next cycle|same cycle|latency|writing|reading|sets?|clears?|asserts?|"
                      r"deasserts?|empties|enables?|disables?|ignores?|stalls?)\b", re.I)
OPEN = re.compile(r"\b(not (?:yet )?(?:been )?decided|undecided|TBD|TBC|to be (?:determined|defined|decided|confirmed)|"
                  r"implementation[- ]defined|unspecified|not specified|left open|open issue)\b", re.I)
REL_RX = [
    ("priority", re.compile(r"\b(priority|precedence|overrides?|takes? priority|wins)\b", re.I)),
    ("precedes", re.compile(r"\b((?:\d+|one|two|three|four|five|a single) cycles? (?:after|later|before)|next cycle|following cycle)\b", re.I)),
    ("clears", re.compile(r"\b(clears?|deasserts?|de-asserts?|lowers?|is cleared|are cleared|empties|flush(?:es)?)\b", re.I)),
    ("sets", re.compile(r"\b(sets?|asserts?|raises?|is set|is asserted|drives?)\b", re.I)),
    ("enables", re.compile(r"\b(enables?|allows?|gates?|permits?)\b", re.I)),
    ("blocks", re.compile(r"\b(disables?|blocks?|stalls?|holds?|prevents?|masks?|suppress(?:es)?)\b", re.I)),
    ("causes", re.compile(r"\b(goes to|go to|moves to|transitions? to|enters?|returns? to|causes?|triggers?|results? in|leads? to)\b", re.I)),
]


def sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.;!?])\s+(?=[A-Z(\[])", text) if s.strip()]


# ---------------------------------------------------------------------------
def entities(facts: dict) -> dict[str, dict]:
    """name -> {kind, key}. Field names are matched as REG.FIELD, or bare when the name is unique."""
    ents: dict[str, dict] = {}
    for s in facts.get("signals", []):
        kind = "input" if s.get("dir") == "IN" else "output" if s.get("dir") == "OUT" else "other"
        ents[s["n"]] = {"kind": kind, "key": s["n"]}
    field_count: dict[str, int] = defaultdict(int)
    for r in facts.get("registers", []):
        ents.setdefault(r["n"], {"kind": "register", "key": r["n"]})
        for f in r.get("fields", []):
            field_count[f["n"]] += 1
    for r in facts.get("registers", []):
        short = re.search(r"\(([a-z][a-z0-9]{2,})\)|^([a-z][a-z0-9]{2,})\b", r["n"])  # "... (hstatus)" or "hvip (standard bits 15:0)"
        short = short and (short.group(1) or short.group(2))
        if short:
            ents.setdefault(short, {"kind": "register", "key": r["n"]})
        for f in r.get("fields", []):
            if RESERVED.match(f["n"]):
                continue
            acc = (f.get("acc") or "").lower()
            command = re.search(r"\b(flush|start|trigger|kick|launch|abort|enable|soft reset|reset the|go)\b", f.get("d", ""), re.I)
            kind = "control" if acc in ("rw", "wo", "w", "r/w", "w1s") or command else "status"
            key = f"{r['n']}.{f['n']}"
            ents[key] = {"kind": kind, "key": key}
            if short:  # prose writes "hstatus.GVA"
                ents.setdefault(f"{short}.{f['n']}", {"kind": kind, "key": key})
            if field_count[f["n"]] == 1 and len(f["n"]) >= 2:
                ents.setdefault(f["n"], {"kind": kind, "key": key})
    for m in facts.get("fsm", []):
        for st in m["states"]:
            ents.setdefault(st["n"], {"kind": "error" if is_error_state(st) else "state", "key": st["n"]})
    for b in facts.get("blocks", []):
        ents.setdefault(b["n"], {"kind": "block", "key": b["n"]})
    return ents


def _ent_rx(name: str) -> re.Pattern:
    return re.compile(rf"(?<![\w.]){re.escape(name)}(?![\w]|\.\w)")


def mentions(text: str, ents: dict[str, dict], rx: dict) -> list[str]:
    found = []
    for name, e in ents.items():
        if rx[name].search(text) and e["key"] not in found:
            found.append(e["key"])
    # a bare field also matched as REG.FIELD: keep one
    return found


def index_and_requirements(doc: SpecDoc, facts: dict) -> None:
    ents = entities(facts)
    rx = {n: _ent_rx(n) for n in ents}
    index: dict[str, list[int]] = defaultdict(list)
    reqs, opens = [], []
    for ln in doc.lines:
        if ln.kind == "h":
            continue
        for key in mentions(ln.text, ents, rx):
            if ln.id not in index[key]:
                index[key].append(ln.id)
        if ln.kind == "t":
            continue
        for snt in sentences(ln.text):
            ent = mentions(snt, ents, rx)
            strength = ("MUST" if MUST.search(snt) else "SHOULD" if SHOULD.search(snt) else "MAY" if MAY.search(snt)
                        else "BEHAVIOR" if BEHAVIOR.search(snt) and ent else "")
            if OPEN.search(snt):
                opens.append({"t": snt, "s": [ln.id]})
            if strength:
                reqs.append({"id": f"REQ-{len(reqs) + 1:03d}", "t": snt, "k": strength, "ents": ent, "s": [ln.id]})
    facts["requirements"] = reqs
    facts["index"] = dict(index)
    facts["open_text"] = opens
    facts["entity_kinds"] = {e["key"]: e["kind"] for e in ents.values()}


def infer_relations(facts: dict, model_lines: set[int] | None = None) -> list[dict]:
    """Low-confidence edges from one sentence: A ... verb ... B in the same clause, no comma between.
    Sentences the model already turned into relations are skipped (its reading is better)."""
    out = []
    kinds = facts.get("entity_kinds", {})
    model_lines = model_lines or set()
    for r in facts.get("requirements", []):
        if len(r["ents"]) < 2 or set(r["s"]) & model_lines:
            continue
        t = r["t"]
        locs = []
        for e in r["ents"]:
            m = _ent_rx(e).search(t) or _ent_rx(e.split(".")[-1]).search(t)
            if m:
                locs.append((m.start(), m.end(), e))
        locs.sort()
        for (s0, e0, a), (s1, e1, b) in zip(locs, locs[1:]):
            between = t[e0:s1]
            if re.search(r"[,;:]", between) or len(between) > 90 or a == b or re.search(r"\b(and|or)\s+(the\s+)?$", between):
                continue
            if CLOCK_RX.search(a) or CLOCK_RX.search(b):
                continue
            if kinds.get(a) in ("state", "error") and kinds.get(b) in ("state", "error"):
                continue  # state-to-state is already in the FSM
            if b.startswith(a + ".") or a.startswith(b + "."):
                continue
            hits = [(m.start(), name) for name, rx in REL_RX for m in rx.finditer(between)]
            if not hits:
                continue
            rel = max(hits)[1]  # the verb nearest to B
            cyc = ""
            m = re.search(r"\b(\d+|one|two|three|four|five|a single)\s+cycles?\b", t, re.I)
            if rel == "precedes" and m:
                cyc = str(NUM_WORDS.get(m.group(1).lower(), m.group(1)))
            cond = re.search(r"\b(is|are|goes|becomes)\s+(0|1|low|high|set|clear|asserted|deasserted)\b", between, re.I)
            out.append({"a": a, "r": rel, "b": b, "when": f"{a} {cond.group(0)}" if cond else "", "cyc": cyc,
                        "s": r["s"], "conf": "low", "src": r["id"]})
    return out


def _resolve(name: str, low: dict[str, str]) -> list[str]:
    """Model endpoint -> entity keys: "hstatus.VTSR=1" -> the VTSR field, "mstatus/mstatush.MPV" -> mstatush.MPV,
    "hstatus.SPV and sstatus.SPP" -> both fields (only if every part resolves)."""
    def one(n):
        n = re.sub(r"\s*(=|\[|\bbits?\b|\bstate\b).*$", "", n.strip()).strip()
        n = re.sub(r"^(writ\w*|set\w*|clear\w*)\s+(to\s+)?", "", n, flags=re.I)
        for c in [n, *(f"{reg}.{n.split('.', 1)[1]}" for reg in n.split(".")[0].split("/") if "." in n)]:
            if c.lower() in low:
                return low[c.lower()]
        return None
    for parts in ([name], re.split(r"\s+(?:and|or)\s+|,\s*", name)):
        keys = [one(p) for p in parts]
        if all(keys):
            return keys
    return []


def merge_relations(model_rels: list[dict], inferred: list[dict], facts: dict) -> list[dict]:
    """Model endpoints are matched to entities; the rest ("trap into HS-mode", "SRET") become event nodes.
    A field with no stated access that drives something is software-written configuration: control."""
    kinds = facts["entity_kinds"]
    low = {k.lower(): e["key"] for k, e in entities(facts).items()}
    out, seen = [], set()
    for r in model_rels:
        a0, b0 = str(r.get("a") or "").strip(), str(r.get("b") or "").strip()
        if not a0 or not b0:
            continue
        for a in _resolve(a0, low) or [a0]:
            for b in _resolve(b0, low) or [b0]:
                key = (a.lower(), b.lower())
                if key in seen or a == b:
                    continue
                seen.add(key)
                for x in (a, b):
                    kinds.setdefault(x, "error" if re.search(r"\b(exception|fault)\b", x, re.I) else "event")
                out.append({"a": a, "r": r.get("r") or "related", "b": b, "when": r.get("when") or (a0 if "=" in a0 else ""),
                            "cyc": str(r.get("cyc") or ""), "s": r.get("s", []), "conf": "high", "src": "model"})
    acc = {f"{reg['n']}.{f['n']}": f.get("acc") for reg in facts.get("registers", []) for f in reg.get("fields", [])}
    for r in out:
        if kinds.get(r["a"]) == "status" and not acc.get(r["a"]) and r["r"] not in ("reports via", "related"):
            kinds[r["a"]] = "control"
    for r in inferred:
        key = (r["a"].lower(), r["b"].lower())
        if key in seen or (key[1], key[0]) in seen:
            continue
        seen.add(key)
        out.append(r)
    return out


# ---------------------------------------------------------------------------
def _num(v) -> int | None:
    v = str(v or "").strip().lower().replace("_", "")
    m = re.match(r"^(?:\d+)?'([bhd])([0-9a-fxz]+)$", v)
    try:
        if m:
            return int(m.group(2), {"b": 2, "h": 16, "d": 10}[m.group(1)])
        if v.startswith("0x"):
            return int(v, 16)
        if v.startswith("0b"):
            return int(v, 2)
        if re.fullmatch(r"\d+", v):
            return int(v)
    except ValueError:
        return None
    return None


def _say(facts, cat, sev, text, q, s, ents=(), scen=None):
    g = {"cat": cat, "sev": sev, "t": text, "q": q, "s": list(s)[:3], "ents": list(ents)}
    if scen:
        g["scen"] = scen
    facts["gaps"].append(g)


def find_errors(facts: dict, doc: SpecDoc) -> list[dict]:
    rels = facts.get("relations", [])
    errs: dict[str, dict] = {}
    for e in facts.get("model_errors", []):
        errs.setdefault(e["n"], {"n": e["n"], "kind": "condition", "s": e.get("s", [])})
        errs[e["n"]].update({k: e.get(k, "") for k in ("detect", "report", "clear", "recover") if e.get(k)})

    def covered(name: str) -> bool:  # already part of a known error (its state, report or recovery)
        return any(re.search(rf"(?<![\w.]){re.escape(name)}(?![\w])", " ".join(str(v) for v in e.values()), re.I)
                   for e in errs.values())
    for m in facts.get("fsm", []):
        for st in m["states"]:
            if is_error_state(st) and not covered(st["n"]):
                errs[st["n"]] = {"n": st["n"], "kind": "state", "s": st.get("s", [])[:1]}
    reporters = []
    for s in facts.get("signals", []):
        if ERROR_RX.search(s["n"]):
            reporters.append((s["n"], s["s"]))
    for r in facts.get("registers", []):
        for f in r.get("fields", []):
            if ERROR_RX.search(f["n"]) or ERROR_RX.search(f.get("d", "")):
                reporters.append((f"{r['n']}.{f['n']}", f["s"]))
    for name, src in reporters:
        if covered(name) or covered(name.split(".")[-1]):
            continue
        # attach to the error whose state sets it, if any
        owner = next((x["a"] for x in facts.get("relations", []) if x["b"] == name and x["a"] in errs), None)
        if owner:
            errs[owner]["report"] = ", ".join(filter(None, [errs[owner].get("report", ""), name]))
        elif not errs:
            errs[name] = {"n": name, "kind": "signal" if "." not in name else "status field", "s": src}
    reqs = facts.get("requirements", [])
    for e in errs.values():
        name = e["n"].split(".")[-1]
        related = [r for r in reqs if name in r["t"] or name.lower() in r["t"].lower()]
        if not e.get("detect"):
            d = next((r for r in related if re.search(r"\b(if|when|on)\b", r["t"], re.I)), None)
            if d:
                e["detect"] = d["t"]
                e["s"] = e.get("s", []) + d["s"]
        if not e.get("report"):
            outs = [x["b"] for x in rels if x["a"] == e["n"] and facts["entity_kinds"].get(x["b"]) in ("output", "status")]
            ins = [x["a"] for x in rels if x["b"] == e["n"] and facts["entity_kinds"].get(x["a"]) in ("output", "status")]
            if outs or ins:
                e["report"] = ", ".join(dict.fromkeys(outs + ins))
        if not e.get("clear"):
            c = next((r for r in reqs if re.search(r"\bclear", r["t"], re.I) and (name in r["t"] or any(p in r["t"] for p in (e.get("report") or "").split(", ") if p))), None)
            if c:
                e["clear"] = c["t"]
        if not e.get("recover"):
            rec = next((r for r in related if re.search(r"\b(left only by reset|only by reset|until reset|recover|returns? to|leaves?)\b", r["t"], re.I)), None)
            if rec:
                e["recover"] = rec["t"]
    return list(errs.values())


def gap_checks(doc: SpecDoc, facts: dict) -> None:
    facts["gaps"] = []
    idx = facts.get("index", {})
    reqs = facts.get("requirements", [])
    alltext = " ".join(l.text for l in doc.lines if l.kind not in ("t", "h"))  # search all prose, not only REQs
    table_lines = {lid for t in doc.tables for lid in t.line_ids}
    sigs = facts.get("signals", [])

    def text_mentions(key):
        return [i for i in idx.get(key, []) if i not in table_lines]

    # G1/G2: signals
    for s in sigs:
        if CLOCK_RX.search(s["n"]) or RESET_RX.search(s["n"]):
            continue
        if not text_mentions(s["n"]):
            _say(facts, "signal", "medium" if not s.get("d") else "low",
                 f"`{s['n']}` appears only in the signal table; when it changes and what it affects is not described.",
                 f"When is {s['n']} asserted/deasserted, and what does it affect?", s["s"], [s["n"]])
        if s.get("dir") == "OUT" and str(s.get("rst", "")).strip() in ("", "-", "?", "n/a"):
            _say(facts, "reset", "medium", f"Reset value of output `{s['n']}` is not stated.",
                 f"What is the value of {s['n']} during and right after reset?", s["s"], [s["n"]])
    # G3-G6: registers
    for r in facts.get("registers", []):
        fields = r.get("fields", [])
        placed = [f for f in fields if f["msb"] is not None]  # some specs give fields without bit positions
        bits: dict[int, str] = {}
        for f in fields:
            for b in (range(f["lsb"], f["msb"] + 1) if f["msb"] is not None else ()):
                if b in bits:
                    _say(facts, "register", "high", f"{r['n']}: fields {bits[b]} and {f['n']} overlap at bit {b}.",
                         f"Which field owns bit {b} of {r['n']}?", f["s"], [r["n"]])
                bits[b] = f["n"]
            if RESERVED.match(f["n"]):
                continue
            key = f"{r['n']}.{f['n']}"
            acc = (f.get("acc") or "").upper()
            # Inside its register's own section a field is named bare ("Field GVA is written ..."), even when
            # other registers have a field of the same name.
            own = {doc.lines[i].sec for i in f["s"] if 0 <= i < len(doc.lines)}
            bare = _ent_rx(f["n"])
            if not text_mentions(key) and not any(l.sec in own and l.id not in table_lines and l.kind != "cap"
                                                  and bare.search(l.text) for l in doc.lines):
                side = acc in ("W1C", "W1S", "RC", "RS", "WC", "RW1C")
                what = ("what sets it in hardware and what the write/read side effect does" if side
                        else "what writing it does" if acc in ("RW", "WO", "W", "R/W") else "what sets and clears it")
                _say(facts, "register", "high" if side else "medium",
                     f"`{key}` ({acc or 'access ?'}) is only in the register table; {what} is not described in the text.",
                     f"What exactly does {key} do, and when does it change?", f["s"], [key])
            action = re.search(rf"writ\w*\s+(?:a\s+)?1\s+to\s+(?:\w+\.)?{re.escape(f['n'])}[^.]*\b(empt|start|trigger|flush|reset|launch|abort|kick|clear)\w*",
                               alltext, re.I)
            if acc in ("W1C", "RW1C") and action:
                _say(facts, "register", "high",
                     f"`{key}` is marked W1C (write-1-to-clear a status bit) but the text uses it as a command (“{action.group(0)[:70]}”). "
                     "The access type may be wrong (W1S/WO, self-clearing?), and what it reads back is unclear.",
                     f"Is {key} a self-clearing command bit? What does it read back, and how long does the action take?", f["s"], [key])
            elif acc in ("W1C", "RW1C") and not re.search(rf"{re.escape(f['n'])}[^.]*same cycle|same cycle[^.]*{re.escape(f['n'])}", alltext):
                _say(facts, "simultaneity", "medium",
                     f"`{key}` is write-1-to-clear: the spec does not say what happens if software clears it in the same cycle hardware sets it.",
                     f"If {key} is cleared by software in the cycle hardware sets it again, which wins?", f["s"], [key],
                     scen=f"Write 1 to {key} in exactly the cycle the hardware event sets it; also one cycle before and after.")
        if fields and any(re.match(r"^(rsvd|reserved)$", f["n"], re.I) for f in fields) and not re.search(r"reserved[^.]*\b(read|write|zero|0)\b", alltext, re.I):
            _say(facts, "register", "low", f"{r['n']}: read value and write behaviour of reserved bits are not stated.",
                 "Do reserved bits read as 0, and must writes to them be 0?", r["s"][:1], [r["n"]])
        rst = _num(r.get("rst"))
        frs = [(f, _num(f.get("rst"))) for f in placed]
        if rst is not None and fields and len(placed) == len(fields) and all(v is not None for _, v in frs):
            calc = sum(v << f["lsb"] for f, v in frs)
            if calc != rst:
                _say(facts, "contradiction", "high",
                     f"{r['n']}: register reset value {r['rst']} does not match its field reset values (they give 0x{calc:X}).",
                     f"Which reset value of {r['n']} is correct?", r["s"][:1] + [f["s"][0] for f, _ in frs][:1], [r["n"]])
        width = max([f["msb"] for f in placed] + [-1]) + 1
        if fields and width and len(placed) == len(fields):
            missing = [b for b in range(width) if b not in bits]
            if missing:
                bits_txt = f"bit {missing[0]}" if len(missing) == 1 else f"bits {', '.join(map(str, missing[:6]))}" + (" …" if len(missing) > 6 else "")
                _say(facts, "register", "low", f"{r['n']}: {bits_txt} not assigned to any field.",
                     f"Is {bits_txt} of {r['n']} reserved, and what does it read?", r["s"][:1], [r["n"]])
    # G7-G10: state machines
    for m in facts.get("fsm", []):
        name = m.get("name") or "FSM"
        if not m.get("reset"):
            _say(facts, "reset", "high", f"{name}: the reset state is not stated.", f"Which state does {name} enter on reset?", m["s"][:1])
        targets = defaultdict(list)
        for t in m["tr"]:
            targets[t["f"]].append(t)
        prio_text = " ".join(p.get("t", "") for p in facts.get("model_prio", []))
        for st, outs in targets.items():
            distinct = {t["t"] for t in outs if t["t"] != st}
            if len(distinct) >= 2:
                conds = [t.get("c", "?") for t in outs if t["t"] != st]
                if not re.search(r"priority|precedence|overrides|wins|same cycle", prio_text + " " + " ".join(
                        r["t"] for r in reqs if st in r["t"]), re.I):
                    _say(facts, "priority", "high",
                         f"{name}: in `{st}` several exits are possible ({'; '.join(conds[:3])}); which one wins if they happen in the same cycle is not stated.",
                         f"In {st}, if {' and '.join(conds[:2])} occur together, which transition is taken?",
                         [i for t in outs for i in t.get("s", [])][:2], [st],
                         scen=f"In {st}, make {' and '.join(conds[:2])} true in the same cycle; then one cycle apart in both orders; "
                              f"check the next state and every output of both branches.")
        incoming = {t["t"] for t in m["tr"] if t["f"] != t["t"]}
        for st in m["states"]:
            n = st["n"]
            if n not in targets or all(t["t"] == n for t in targets[n]):
                stated = re.search(rf"{re.escape(n)}[^.]*(only by reset|until reset|left only)", alltext) or \
                    re.search(r"left only by reset|only by reset", st.get("d", ""), re.I)
                if not stated:
                    _say(facts, "fsm", "medium", f"{name}: no exit from `{n}` is described.", f"How does {name} leave {n}?", st.get("s", [])[:1], [n])
            if n != m.get("reset") and n not in incoming:
                _say(facts, "fsm", "medium", f"{name}: no transition into `{n}` is described (unreachable?).", f"How is {n} entered?", st.get("s", [])[:1], [n])
        if len(m["states"]) > 2 and not re.search(r"reset[^.]*\b(any|every|all) states?\b|\b(any|every) state[^.]*reset", alltext, re.I):
            _say(facts, "reset", "low", f"{name}: behaviour when reset asserts in the middle of an operation is not described.",
                 f"If reset asserts while {name} is busy (e.g. in {m['states'][min(2, len(m['states']) - 1)]['n']}), what happens to data in flight?", m["s"][:1],
                 scen=f"Assert reset in every {name} state, including mid-transaction; check outputs during reset, on the first cycle after, and that no stale data comes out later.")
    # G12: handshakes
    names = {s["n"].lower(): s for s in sigs}
    for s in sigs:
        mm = re.match(r"(.*?)(valid|vld|req)$", s["n"], re.I)
        if not mm:
            continue
        partner = {"valid": "ready", "vld": "rdy", "req": "ack"}[mm.group(2).lower()]
        p = names.get((mm.group(1) + partner).lower())
        if not p:
            continue
        hold = re.search(rf"{re.escape(s['n'])}[^.]*(until|remain|stay|held|hold|must not (?:be )?(?:de-?)?assert|stable)|"
                         rf"(until|remain|stay|held|hold)[^.]*{re.escape(s['n'])}", alltext, re.I)
        if not hold:
            _say(facts, "protocol", "high",
                 f"`{s['n']}`/`{p['n']}` handshake: the spec does not say whether `{s['n']}` must stay asserted until `{p['n']}` is seen.",
                 f"May {s['n']} be deasserted before {p['n']} is asserted? If so, is the transfer lost?", s["s"][:1] + p["s"][:1], [s["n"], p["n"]],
                 scen=f"Drop {s['n']} before {p['n']} arrives; hold {s['n']} with {p['n']} low for 1, 2 and many cycles; "
                      f"change the data while waiting; back-to-back requests.")
        if partner == "ack" and not re.search(rf"{re.escape(p['n'])}[^.]*(same cycle|pulse|one cycle|held)", alltext, re.I):
            _say(facts, "protocol", "medium", f"`{p['n']}`: whether it is a one-cycle pulse or held, and whether it may come in the same cycle as `{s['n']}`, is not stated.",
                 f"Is {p['n']} a pulse or a level, and can it arrive in the same cycle as {s['n']}?", p["s"][:1], [p["n"]],
                 scen=f"Give {p['n']} in the same cycle as {s['n']}, one cycle later and many cycles later; hold {p['n']} high for several cycles.")
    # G13: interrupts
    for s in sigs:
        if re.search(r"(^|_)(irq|int|intr|interrupt)($|_)", s["n"], re.I):
            if not re.search(rf"{re.escape(s['n'])}[^.]*(clear|deassert|acknowledge|w1c|write 1)|(clear|deassert|acknowledge)[^.]*{re.escape(s['n'])}", alltext, re.I):
                _say(facts, "interrupt", "high", f"How `{s['n']}` is cleared is not stated.",
                     f"What clears {s['n']} (status write, read, reset)?", s["s"], [s["n"]],
                     scen=f"Raise the cause of {s['n']} twice before clearing; clear while the cause is still active; reset with {s['n']} high.")
            if not re.search(r"\b(level|edge|pulse)\b", (s.get("d", "") + " " + " ".join(r["t"] for r in reqs if s["n"] in r["t"])), re.I):
                _say(facts, "interrupt", "medium", f"Whether `{s['n']}` is level or pulse is not stated.", f"Is {s['n']} level-sensitive or a pulse?", s["s"], [s["n"]])
    # G14: errors
    errs = facts.get("errors", [])
    missing: dict[str, list] = defaultdict(list)
    for e in errs:
        # Reported as an exception/trap: taking the trap is the response, there is no error state to clear.
        trap = re.search(r"\b(exception|trap|fault)\b", f"{e['n']} {e.get('report') or ''}", re.I)
        for part in ("report", "clear", "recover"):
            if not e.get(part) and not (part == "report" and e["kind"] in ("status field", "signal")) \
                    and not (trap and part in ("clear", "recover")):
                missing[part].append(e)
    ask = {"report": "How is software told about it (status bit, interrupt)?", "clear": "How is it cleared?",
           "recover": "How does the design recover?"}
    for part, es in missing.items():
        sev = "high" if part != "report" else "medium"
        if len(es) <= 3:
            for e in es:
                _say(facts, "error", sev, f"Error `{e['n']}`: {part} is not described.", f"{e['n']}: {ask[part]}", e.get("s", [])[:1], [e["n"]])
        else:  # many errors missing the same thing: usually one shared rule the spec states elsewhere, or never
            _say(facts, "error", sev, f"For {len(es)} errors, how each is {'reported' if part == 'report' else part + 'ed' if part == 'clear' else 'recovered from'} "
                 f"is not described: " + ", ".join(f"`{e['n']}`" for e in es[:8]) + (" …" if len(es) > 8 else "") + ".",
                 f"Is there one {part} rule for all of these (for example write-1-to-clear of a shared error field), or does each differ?",
                 [i for e in es[:3] for i in e.get("s", [])[:1]], [e["n"] for e in es])
    if len(errs) >= 2 and not re.search(r"priority|precedence|simultaneous|same cycle|at the same time", alltext, re.I):
        names_ = ", ".join(e["n"] for e in errs[:4])
        _say(facts, "priority", "high", f"Several error conditions exist ({names_}); priority when more than one happens at once is not stated.",
             "If two errors happen in the same cycle, which is reported first, and do both set their status?", errs[0].get("s", [])[:1])
    # G15: the spec says itself that something is open
    for o in facts.get("open_text", []):
        _say(facts, "undecided", "high", f"The spec says this is not decided: “{o['t'][:160]}”", "What is the decision?", o["s"])
    # G16: counters vs capacities
    caps = []
    for r in reqs:
        for m in re.finditer(r"\b(?:up to|maximum of|max(?:imum)?|at most)\s+(\d+)\s+(\w+)", r["t"], re.I):
            caps.append((int(m.group(1)), m.group(2), r["s"]))
    for ln in doc.lines:
        for m in re.finditer(r"\b(?:up to|maximum of|at most)\s+(\d+)\s+(\w+)", ln.text, re.I):
            caps.append((int(m.group(1)), m.group(2), [ln.id]))
    seen_caps, uniq = set(), []
    for n, noun, src in caps:
        if (n, noun.lower()) not in seen_caps:
            seen_caps.add((n, noun.lower()))
            uniq.append((n, noun, src))
    facts["capacities"] = uniq
    for reg in facts.get("registers", []):
        for f in reg.get("fields", []):
            if f["msb"] is not None and f["msb"] > f["lsb"] and re.search(r"\b(count|cnt|level|entries|depth|fill|occupancy|number of|ptr|pointer)\b|(count|cnt|ptr)$",
                                                                          f["n"] + " " + f.get("d", ""), re.I):
                w = f["msb"] - f["lsb"] + 1
                for n, noun, src in caps:
                    if (2 ** w - 1) < n and re.search(noun[:5], f.get("d", "") + " " + f["n"], re.I):
                        _say(facts, "contradiction", "high",
                             f"`{reg['n']}.{f['n']}` is {w} bits (max {2 ** w - 1}) but the spec allows up to {n} {noun}.",
                             f"Can {reg['n']}.{f['n']} represent {n}? Should it be {n.bit_length()} bits?", f["s"] + src, [f"{reg['n']}.{f['n']}"],
                             scen=f"Fill to {n - 1}, {n} and {n + 1} {noun}; read {reg['n']}.{f['n']} at each step; check wrap-around and overflow reporting.")
    # G17: width stated in text vs table
    for s in sigs:
        for ln_id in text_mentions(s["n"]):
            t = doc.lines[ln_id].text
            m = re.search(rf"{re.escape(s['n'])}[^.]{{0,40}}?\b(\d+)[- ]bits?\b|(\d+)-bit\s+(?:\w+\s+)?{re.escape(s['n'])}", t)
            if m:
                w = m.group(1) or m.group(2)
                if str(s.get("w")).isdigit() and w != str(s["w"]):
                    _say(facts, "contradiction", "high", f"`{s['n']}` is {s['w']} bits in the table but {w} bits in the text.",
                         f"Is {s['n']} {s['w']} or {w} bits wide?", s["s"] + [ln_id], [s["n"]],
                         scen=f"Drive {s['n']} with all-ones and walking-one patterns over {max(int(w), int(s['w']) if str(s['w']).isdigit() else 0)} bits; check the upper bits are not dropped or ignored.")
    # G17b: widths given as a parameter whose value is never stated
    for s in sigs:
        w = str(s.get("w", "")).strip()
        params = [p for p in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", w) if not re.fullmatch(r"[xX]|h|b|d", p)]
        for prm in dict.fromkeys(params):
            defined = re.search(rf"\b{re.escape(prm)}\b\s*(=|:=|is|of|equals|defaults? to)\s*\d+|\bparameter\b[^.]*\b{re.escape(prm)}\b[^.]*\d+"
                                rf"|\b{re.escape(prm)}\b[^.]*\b(range|between|from)\b[^.]*\d+", alltext, re.I)
            if not defined:
                _say(facts, "parameter", "medium",
                     f"`{s['n']}` has width `{w}`, but the value or legal range of `{prm}` is not stated.",
                     f"What values can {prm} take (default, minimum, maximum), and which configurations must be verified?", s["s"], [s["n"]],
                     scen=f"Build with the smallest, default and largest {prm}; drive {s['n']} with all-zeros, all-ones and the top bit only.")
    # G18/G19: clocks and reset
    clocks = [s for s in sigs if CLOCK_RX.search(s["n"])]
    if len(clocks) > 1 and not re.search(r"synchroni|clock domain crossing|cdc|asynchronous", alltext, re.I):
        _say(facts, "cdc", "high", f"{len(clocks)} clocks ({', '.join(c['n'] for c in clocks)}) but no clock-domain crossing is described.",
             "Which signals cross between these clocks, and how are they synchronised?", clocks[0]["s"])
    for s in sigs:
        if RESET_RX.search(s["n"]) and not re.search(r"\b(asynchronous|synchronous|async|sync)\b", s.get("d", "") + " " + alltext, re.I):
            _say(facts, "reset", "medium", f"Whether `{s['n']}` is synchronous or asynchronous is not stated.",
                 f"Is {s['n']} synchronous or asynchronous, and how is it de-asserted?", s["s"], [s["n"]])
    # severity order
    order = {"high": 0, "medium": 1, "low": 2}
    facts["gaps"].sort(key=lambda g: order.get(g["sev"], 3))


# ---------------------------------------------------------------------------
# Why each kind of finding matters for verification, and the scenarios it points to.
IMPACT = {
    "priority": ("When two conditions fire in the same cycle the RTL silently picks one; tests that exercise each "
                 "condition alone never see the conflict, and the reference model may pick the other.",
                 "Make the competing conditions true in the same cycle, and one cycle apart in both orders."),
    "simultaneity": ("Same-cycle races (hardware sets while software clears, writes during activity) are where RTL and "
                     "reference models most often disagree.",
                     "Hit the race in the same cycle; repeat while the design is busy in each state."),
    "protocol": ("Interface rules decide what the protocol checker must flag and what the driver may do; a missing "
                 "rule means the checker and the RTL can both be 'right'.",
                 "Drop the request before the response; hold it for many cycles with no response; back-to-back "
                 "transfers; response in the same cycle as the request."),
    "backpressure": ("Stall behaviour decides whether data can be lost, duplicated or reordered.",
                     "Stall for 1, 2 and many cycles; stall exactly when the buffer is full or empty; release and stall again."),
    "interrupt": ("Without a clear and level/pulse rule the scoreboard cannot predict the interrupt line.",
                  "Raise the event twice before clearing; clear while the cause is still active; reset with the interrupt pending."),
    "error": ("The expected state after an error (what is reported, what is cleared, how traffic resumes) is the "
              "expected result of every error test.",
              "Inject the error in every state; two errors together; error at reset release; recover, then run normal traffic."),
    "contradiction": ("Designers and verifiers may follow different parts of the spec, so both can pass their own checks.",
                      "Exercise the value under both readings (e.g. the larger width, the full capacity) until the owner decides."),
    "register": ("Register side effects and reserved-bit behaviour are rarely checked unless written down.",
                 "Access each field at reset, during activity and with reserved bits set; check other fields are unaffected."),
    "reset": ("Reset values and mid-operation reset define the very first check of every test and the recovery checks.",
              "Assert reset in every state and mid-transaction; check outputs during reset and on the first cycle after."),
    "cdc": ("Clock-domain crossings need their own checks; functional tests at one clock ratio hide them.",
            "Run several clock ratios; change the crossing signal near the destination clock edge."),
    "parameter": ("Each legal parameter value is a different design; untested configurations are untested designs.",
                  "Build and run the smallest, default and largest legal values; check widths at the boundaries."),
    "undecided": ("A test cannot have an expected result until the behaviour is decided.",
                  "Hold these tests, or write the expectation for each option so either decision can be checked."),
    "signal": ("Signals with no described behaviour get no checks.",
               "Find what the RTL does with it, confirm with the spec owner, then add an expectation."),
    "fsm": ("Unreachable or dead-end states hide lock-ups.",
            "Try to reach and leave the state; add a timeout check for lock-up."),
    "consistency": ("Facts from different sections do not fit together; the RTL will follow one of them.",
                    "Combine the conditions from both sections in one scenario."),
}
IMPACT["extraction"] = ("The tool may have misread this part of the spec; findings and diagrams built on it can be wrong.",
                        "Check the cited page against the guide before relying on it.")
DEFAULT_IMPACT = ("An unstated behaviour means the expected result is a guess.", "Ask, then add the scenario that exercises it.")


# A finding about the tool's own reading of the spec, not about the spec: kept, but apart and low.
EXTRACTION_RX = re.compile(r"\bas extracted\b|\btruncated\b|\bgarbled\b|\bextraction\b|\bparsed (table|text)\b", re.I)


def enrich(gaps: list[dict]) -> None:
    for g in gaps:
        if EXTRACTION_RX.search(g["t"]):
            g["cat"], g["sev"] = "extraction", "low"
        why, scen = IMPACT.get(g["cat"], DEFAULT_IMPACT)
        g.setdefault("why", why)
        g.setdefault("scen", scen)


# ---------------------------------------------------------------------------
CROSS_SYSTEM = ("You review a summary of facts extracted from a hardware specification. Find what a verification engineer "
                "would miss: priorities between simultaneous events, interactions between registers and signals, reset and "
                "error interactions, inconsistent numbers, protocol corner cases. Only report issues that involve the listed "
                "facts, cite fact IDs in \"f\", and do not repeat the known gaps. Reply with one minified JSON object only.")


def crosscheck(facts: dict, provider: Provider, log=print) -> None:
    lines, fmap = [], {}

    def add(text, src):
        fid = f"F{len(fmap) + 1}"
        fmap[fid] = src
        lines.append(f"{fid} {text}")

    for s in facts.get("signals", [])[:60]:
        add(f"signal {s['n']} {s.get('dir', '')} w={s.get('w', '')} rst={s.get('rst', '')}: {s.get('d', '')[:60]}", s["s"])
    for r in facts.get("registers", [])[:20]:
        fl = "; ".join(f"{f['n']}[{f['msb']}:{f['lsb']}] {f.get('acc', '')} rst={f.get('rst', '')}" for f in r.get("fields", [])[:12])
        add(f"register {r['n']} @{r.get('off', '')} rst={r.get('rst', '')}: {fl}", r["s"])
    for m in facts.get("fsm", []):
        tr = "; ".join(f"{t['f']}->{t['t']} if {t.get('c', '')}" for t in m["tr"][:20])
        add(f"fsm {m.get('name')} reset={m.get('reset')}: {tr}", m["s"])
    for x in facts.get("relations", [])[:40]:
        add(f"rel {x['a']} {x['r']} {x['b']}" + (f" when {x['when']}" if x.get("when") else "") + (f" +{x['cyc']}cyc" if x.get("cyc") else ""), x["s"])
    for e in facts.get("errors", [])[:12]:
        add(f"error {e['n']}: detect={e.get('detect', '?')[:60]} report={e.get('report', '?')} clear={e.get('clear', '?')[:40]} recover={e.get('recover', '?')[:40]}", e.get("s", []))
    for r in [r for r in facts.get("requirements", []) if r["k"] == "MUST"][:25]:
        add(f"req {r['t'][:140]}", r["s"])
    known = "; ".join(g["t"][:90] for g in facts.get("gaps", [])[:25])
    user = ('Return {"hidden":[{"cat":"priority|simultaneity|reset|register|interrupt|cdc|protocol|consistency|other",'
            '"sev":"high|medium|low","t":"what is hidden or inconsistent","q":"question for the spec owner","f":["F1"]}]} (max 12)\n'
            f"KNOWN GAPS: {known}\nFACTS:\n" + "\n".join(lines))
    try:
        data = parse_json(provider.ask(CROSS_SYSTEM, user, 1800, tag="crosscheck"))
    except Exception as e:  # noqa: BLE001
        log(f"    ! cross-check skipped: {e}")
        return
    n = 0
    for h in data.get("hidden") or []:
        if not isinstance(h, dict) or not h.get("t"):
            continue
        src = [i for fid in h.get("f") or [] if fid in fmap for i in fmap[fid][:1]]
        if not src:
            continue
        facts["gaps"].append({"cat": h.get("cat", "other"), "sev": h.get("sev", "medium"), "t": h["t"], "q": h.get("q", ""),
                              "s": src[:3], "ents": [], "by": "cross-check"})
        n += 1
    log(f"      cross-check: {n} additional hidden issues")


def run(doc: SpecDoc, facts: dict, provider: Provider | None = None, crosscheck_on: bool = True, log=print) -> dict:
    index_and_requirements(doc, facts)
    model_lines = {i for x in facts.get("model_rel", []) for i in x.get("s", [])}
    inferred = infer_relations(facts, model_lines)
    facts["relations"] = merge_relations(facts.get("model_rel", []), inferred, facts)
    facts["errors"] = find_errors(facts, doc)
    gap_checks(doc, facts)
    from . import insights  # needs errors and relations
    g = insights.build_graph(facts)
    alltext = " ".join(l.text for l in doc.lines if l.kind not in ("t", "h"))
    insights.extra_checks(facts, g, lambda *a, **k: _say(facts, *a, **k), alltext)
    facts["dependency_edges"] = g["edges"]
    order = {"high": 0, "medium": 1, "low": 2}
    facts["gaps"].sort(key=lambda x: order.get(x["sev"], 3))
    if provider is not None and provider.enabled and crosscheck_on and not facts.get("pending"):
        crosscheck(facts, provider, log)
    return facts
