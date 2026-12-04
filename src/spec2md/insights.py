"""Connect the facts: what a verification engineer works out by hand from a spec.

  graph        one dependency graph: stated/inferred relations + FSM transitions (the signals and
               fields in a transition condition trigger the target state) + what each state drives
  impact       for every register field and input: everything it eventually affects (downstream),
               for every output and status field: everything that can change it (upstream), with paths
  walkthrough  the main operation, step by step: state, what moves it on, which signals and register
               fields matter there, what it drives, which open questions touch that step
  scenarios    verification scenarios the spec implies but never lists: configuration change in the
               middle of an operation, unexpected input in a state, competing events in one cycle,
               each error in each state, hardware/software races on status, boundaries, reset in every
               state, handshake stress, aborting the main flow at each step
  checks       extra hidden-information checks that need the graph: when a register write takes
               effect, counter wrap vs saturate, interrupts with no mask or enable
All of it is code over the extracted facts: 0 tokens.
"""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict, deque

from .diagrams import CLOCK_RX, RESERVED, RESET_RX, event_of, is_error_state

CTRL_KINDS = ("control",)
SINK_KINDS = ("output", "status")


def _rx(name: str) -> re.Pattern:
    return re.compile(rf"(?<![\w.]){re.escape(name)}(?![\w]|\.\w)", re.I)


def gap_key(g: dict) -> str:
    """Stable ID for a finding across runs (the H-nn numbers can change)."""
    text = re.sub(r"\W+", " ", g["t"].lower()).strip()
    return hashlib.sha1(f"{g['cat']}|{text}".encode()).hexdigest()[:10]


def short_name(key: str) -> str:
    """'Hypervisor status register (hstatus).VTSR' or 'hvip (standard bits 15:0).VSEIP' -> 'hstatus.VTSR' / 'hvip.VSEIP'."""
    m = re.match(r"^(?:.*\(([a-z][a-z0-9]{2,})\)[^.]*|([a-z][a-z0-9]{2,}) \([^)]*\))(\..+)?$", key)
    return f"{m.group(1) or m.group(2)}{m.group(3) or ''}" if m else key


MUST_CATS = ["undecided", "contradiction", "priority", "fsm", "protocol", "error", "reset", "simultaneity", "interrupt",
             "consistency", "register", "cdc", "parameter", "latency"]


def must_know(gaps: list[dict], n: int = 10) -> list[dict]:
    """The findings to read before writing the test plan: by severity, then by how often that kind of gap changes
    the plan (undecided behaviour first, timing details last); tool-extraction doubts are never in it."""
    rank = {c: i for i, c in enumerate(MUST_CATS)}
    sev = {"high": 0, "medium": 1, "low": 2}
    pool = [x for x in gaps if x.get("cat") != "extraction" and x.get("sev") in ("high", "medium") and not x.get("answer")]
    return sorted(pool, key=lambda x: (sev[x["sev"]], rank.get(x["cat"], len(rank))))[:n]


def cycle_level(facts: dict) -> bool:
    """Hardware IP specs (ports, waveforms) are tested cycle by cycle; architectural specs (ISA, CSRs, modes)
    instruction by instruction. Scenario wording and the timing checks follow."""
    return bool(facts.get("timing")) or sum(s.get("dir") in ("IN", "OUT") for s in facts.get("signals", [])) >= 2


def missing_events(m: dict) -> list[tuple[str, list[str], list[str]]]:
    """(event, states it is described in, states it is not) for events that move the FSM out of 2+ states:
    such an event can happen anywhere, so a state with no rule for it is a hole in the spec ("SRET in VS-mode")."""
    srcs: dict[str, set] = defaultdict(set)
    into: dict[tuple, set] = defaultdict(set)
    label: dict[str, str] = {}
    for t in m["tr"]:
        ev = event_of(t.get("c"))
        if ev and len(ev) > 1 and not ev.isdigit():
            srcs[ev.lower()].add(t["f"])
            into[(ev.lower(), t["t"])].add(t["f"])
            label.setdefault(ev.lower(), ev)
    # Global events only: the same event leads to the same state from 2+ states (a trap into M-mode from every mode,
    # reset -> unavailable). "buffer has space" and "buffer overflow" share a first word but are not one event.
    glob = {k for (k, _), v in into.items() if len(v) >= 2}
    live = [s["n"] for s in m["states"] if not is_error_state(s)]
    return [(label[k], sorted(v), [s for s in live if s not in v]) for k, v in srcs.items()
            if k in glob and any(s not in v for s in live)]


def _effects(facts: dict, g: dict, t: dict) -> list[str]:
    """What a transition's event writes, from relations of an event node named like the condition's first word and
    naming the target state or none: "trap into HS-mode sets hstatus.SPV" for VS-mode -> HS-mode on a trap."""
    ev = event_of(t.get("c")).lower()
    states = {s["n"] for m in facts.get("fsm", []) for s in m["states"]}
    out = []
    for e in g["edges"]:
        a = e["a"]
        if not ev or g["kinds"].get(a) != "event" or e["rel"] in ("transition", "triggers") or a.split()[0].lower() != ev:
            continue
        to = [x for x in states if re.search(rf"\b(?:into|to)\s+(?:the\s+)?{re.escape(x)}(?![\w-])", a, re.I)]
        frm = [x for x in states if re.search(rf"\b(?:from|in)\s+(?:the\s+)?{re.escape(x)}(?![\w-])", a, re.I)]
        if (to and t["t"] not in to) or (frm and t["f"] not in frm):  # "trap into HS-mode" is not a trap into M-mode
            continue
        out.append(f"{e['rel']} {e['b']}")
    return list(dict.fromkeys(out))


# ---------------------------------------------------------------------------
def build_graph(facts: dict) -> dict:
    kinds = dict(facts.get("entity_kinds", {}))
    for e in facts.get("errors", []):
        kinds.setdefault(e["n"], "error")
    names = sorted(kinds, key=len, reverse=True)
    rx = {n: _rx(n) for n in names}

    def ents_in(text: str) -> list[str]:
        found = []
        for n in names:
            if rx[n].search(text or "") and not any(n in f for f in found):
                found.append(n)
        return found

    edges: list[dict] = []
    seen = set()

    def add(a, b, rel, why, s, cyc="", conf="high"):
        if a == b or (a, b, rel) in seen or a not in kinds or b not in kinds:
            return
        seen.add((a, b, rel))
        edges.append({"a": a, "b": b, "rel": rel, "why": why, "s": list(s or [])[:2], "cyc": cyc, "conf": conf})

    for r in facts.get("relations", []):
        add(r["a"], r["b"], r["r"], f"{r['a']} {r['r']} {r['b']}" + (f" when {r['when']}" if r.get("when") else ""),
            r.get("s"), r.get("cyc", ""), r.get("conf", "high"))
    for m in facts.get("fsm", []):
        for t in m["tr"]:
            add(t["f"], t["t"], "transition", f"{t['f']} → {t['t']}" + (f" when {t['c']}" if t.get("c") else ""), t.get("s"))
            for e in ents_in(t.get("c", "")):
                add(e, t["t"], "triggers", f"{e} in condition of {t['f']} → {t['t']}: {t.get('c')}", t.get("s"))
    for e in facts.get("errors", []):
        for st in ents_in(e.get("detect", "")):
            if kinds.get(st) in ("state",):
                add(st, e["n"], "can raise", f"{e['n']} is detected in {st}", e.get("s"))
        for rep in [x.strip() for x in (e.get("report") or "").split(",") if x.strip()]:
            add(e["n"], rep, "reports via", f"{e['n']} is reported via {rep}", e.get("s"))
        for st in [m_["n"] for m in facts.get("fsm", []) for m_ in m["states"] if is_error_state(m_)]:
            if re.search(re.escape(st), (e.get("recover") or "") + " " + (e.get("detect") or ""), re.I):
                add(e["n"], st, "enters", f"{e['n']} leads to {st}", e.get("s"))
    out = defaultdict(list)
    inc = defaultdict(list)
    for e in edges:
        out[e["a"]].append(e)
        inc[e["b"]].append(e)
    return {"kinds": kinds, "edges": edges, "out": out, "in": inc, "ents_in": ents_in}


def _walk(g: dict, start: str, direction: str, max_depth: int = 5) -> dict[str, list[dict]]:
    """Shortest dependency path from start to every reachable node.
    State-to-state transitions are not followed: each later transition has its own trigger, so following
    them would make anything that starts the FSM look like it affects everything."""
    adj = g["out"] if direction == "down" else g["in"]
    paths = {start: []}
    q = deque([start])
    while q:
        n = q.popleft()
        if len(paths[n]) >= max_depth:
            continue
        for e in adj[n]:
            if e["rel"] == "transition":
                continue
            nxt = e["b"] if direction == "down" else e["a"]
            if nxt not in paths:
                paths[nxt] = paths[n] + [e]
                q.append(nxt)
    paths.pop(start)
    return paths


def path_text(start: str, path: list[dict], direction: str = "down") -> str:
    if direction == "down":
        out = [start]
        for e in path:
            out.append(f"—{e['rel']}{' +' + e['cyc'] + 'cyc' if e.get('cyc') else ''}→ {e['b']}")
    else:
        out = [start]
        for e in path:
            out.append(f"←{e['rel']}— {e['a']}")
    return " ".join(out)


def impact(facts: dict, g: dict) -> dict:
    kinds = g["kinds"]
    down, up = [], []
    for n, k in kinds.items():
        if CLOCK_RX.search(n) or RESET_RX.search(n):
            continue
        if k in CTRL_KINDS + ("input", "event") and g["out"].get(n):
            reach = _walk(g, n, "down")
            if reach:
                down.append({"n": n, "kind": k, "reach": reach,
                             "sinks": [x for x in reach if kinds.get(x) in SINK_KINDS + ("state", "error")]})
        if k in SINK_KINDS and g["in"].get(n):
            reach = _walk(g, n, "up")
            if reach:
                up.append({"n": n, "kind": k, "reach": reach})
    down.sort(key=lambda d: -len(d["reach"]))
    up.sort(key=lambda d: -len(d["reach"]))
    return {"down": down, "up": up}


# ---------------------------------------------------------------------------
def walkthrough(facts: dict, g: dict, gaps: list[dict]) -> list[dict]:
    fsms = facts.get("fsm", [])
    if not fsms:
        return []
    m = max(fsms, key=lambda f: len(f["states"]))
    path = m.get("path") or []
    if len(path) < 2:
        return []
    kinds = g["kinds"]
    steps = []
    if len(path) > 2 and path[-1] == path[0]:
        path = path[:-1] + [None]  # back to the start: the last step closes the loop
    for i, st in enumerate(path):
        if st is None:
            break
        nxt = path[i + 1] if i + 1 < len(path) else None
        if nxt is None and i + 1 < len(path):
            nxt = path[0]
        tr = next((t for t in m["tr"] if t["f"] == st and t["t"] == nxt), None) if nxt else None
        cond = (tr or {}).get("c", "")
        sigs = [e for e in g["ents_in"](cond) if kinds.get(e) in ("input", "output", "other")]
        drives = sorted({e["b"] for e in g["out"].get(st, []) if kinds.get(e["b"]) in SINK_KINDS})
        upstream: dict = {}
        for node in [st, *sigs, *drives]:
            upstream.update(_walk(g, node, "up", 3))
        regs = sorted({n for n in upstream if kinds.get(n) in ("control", "status")} |
                      {n for n in g["ents_in"](cond) if kinds.get(n) in ("control", "status")} |
                      {e["b"] for t in m["tr"] if t["f"] == st for e in g["out"].get(t["t"], []) if kinds.get(e["b"]) == "status"})
        exits = [t for t in m["tr"] if t["f"] == st and t["t"] != nxt]
        touched = {st, *sigs, *regs, *drives}
        qs = [x.get("id") for x in gaps if x.get("id") and (set(x.get("ents", [])) & touched or
              any(re.search(rf"\b{re.escape(n)}\b", x["t"]) for n in touched))]
        steps.append({"n": i + 1, "state": st, "next": nxt, "cond": cond, "signals": sigs, "regs": regs,
                      "drives": drives, "other_exits": [f"{t['t']} ({t.get('c', '?')})" for t in exits],
                      "questions": qs, "s": (tr or {}).get("s") or next((x.get("s", []) for x in m["states"] if x["n"] == st), [])})
    return steps


# ---------------------------------------------------------------------------
def extra_checks(facts: dict, g: dict, say, alltext: str) -> None:
    kinds = g["kinds"]
    cyc = cycle_level(facts)
    # when does a register write take effect?
    late = []
    for e in g["edges"]:
        if kinds.get(e["a"]) == "control" and e["rel"] not in ("transition",) and not e.get("cyc"):
            fld = re.escape(e["a"].split(".")[-1])
            if not re.search(rf"\b{fld}\b[^.]*\b(immediately|next cycle|same cycle|\d+ cycles?|takes effect|after the current|at the end of|next instruction|subsequent)", alltext):
                late.append(e)
    if 0 < len({e["a"] for e in late}) <= 4:  # a few: one precise finding each
        for e in late:
            say("latency", "medium",
                f"When a write to `{e['a']}` takes effect on `{e['b']}` is not stated (same cycle, next cycle, after the current transaction?).",
                f"How many cycles after a write to {e['a']} does {e['b']} change, and does an operation in progress finish first?",
                e["s"], [e["a"], e["b"]],
                scen=f"Write {e['a']} and measure the cycle {e['b']} reacts; repeat while an operation is in progress and when idle.")
    elif late:  # many: one finding, not a wall of near-identical rows
        flds = list(dict.fromkeys(e["a"] for e in late))
        when = "same cycle, next cycle, after the current transaction" if cyc else "next instruction, after a fence, or after the operation in progress"
        say("latency", "medium",
            f"When a write takes effect is not stated for {len(flds)} control fields ({when}?): "
            + ", ".join(f"`{short_name(x)}`" for x in flds[:10]) + (" …" if len(flds) > 10 else "") + ".",
            "Is there one rule for when a write to these fields takes effect, and does an operation in progress finish under the old value?",
            [i for e in late for i in e["s"]][:3], flds,
            scen="Write each field while an operation that depends on it is in progress, and right before one starts.")
    # an event found in some states but not in others. The tool cannot tell "the spec never says" from "the model
    # missed it", so this asks to check the spec first and is never high.
    for m in facts.get("fsm", []):
        for ev, have, miss in missing_events(m):
            say("fsm", "medium",
                f"{m.get('name') or 'FSM'}: no rule for `{ev}` in {', '.join(f'`{x}`' for x in miss)} was found "
                f"(found in {', '.join(f'`{x}`' for x in have)}). Check the spec; if it is not there, ask the spec owner.",
                f"What happens on {ev} in {', '.join(miss)}: ignored, an error or exception, or a transition (to which state)?",
                m.get("s", [])[:1], miss + [ev],
                scen=f"Cause {ev} in {', '.join(miss)}; check the resulting state and every status field.")
    # counters: wrap or saturate?
    for r in facts.get("registers", []):
        for f in r.get("fields", []):
            if f["msb"] is not None and f["msb"] > f["lsb"] and re.search(r"\b(count|cnt|level|entries|fill level|occupancy|number of)\b|(count|cnt)$",
                                                 f["n"] + " " + f.get("d", ""), re.I):
                if not re.search(rf"{re.escape(f['n'])}[^.]*(saturat|wrap|roll|stick|clear on read)|(saturat|wrap|roll)[^.]*{re.escape(f['n'])}", alltext, re.I):
                    w = f["msb"] - f["lsb"] + 1
                    say("register", "medium", f"`{r['n']}.{f['n']}` is a counter; whether it wraps or saturates at {2 ** w - 1} is not stated.",
                        f"What does {r['n']}.{f['n']} do at its maximum: wrap to 0, stay at max, or raise an error?",
                        f["s"], [f"{r['n']}.{f['n']}"],
                        scen=f"Drive {r['n']}.{f['n']} to {2 ** w - 1} and one past it; read it each cycle around the limit.")
    # interrupts without a mask/enable
    irqs = [s for s in facts.get("signals", []) if re.search(r"(^|_)(irq|int|intr|interrupt)($|_)", s["n"], re.I)]
    masks = [f"{r['n']}.{f['n']}" for r in facts.get("registers", []) for f in r.get("fields", [])
             if re.search(r"mask|(^|_)ie($|_)|int_?en|irq_?en", f["n"], re.I)]
    for s in irqs:
        if not masks and not re.search(r"\bmask", alltext, re.I):
            say("interrupt", "medium", f"No mask or enable is described for `{s['n']}`.",
                f"Can software mask {s['n']}? If masked, is the event kept (pending) and raised when unmasked?",
                s["s"], [s["n"]], scen=f"Cause the {s['n']} event while masked (if a mask exists), then unmask; cause it twice before servicing.")


# ---------------------------------------------------------------------------
def scenarios(facts: dict, g: dict, gaps: list[dict]) -> list[dict]:
    kinds = g["kinds"]
    cyc = cycle_level(facts)
    step = "one cycle" if cyc else "one instruction"
    out: list[dict] = []
    longs = sorted((k for k in kinds if short_name(k) != k), key=len, reverse=True)

    def sh(text: str) -> str:  # long register titles make scenario rows unreadable
        for k in longs:
            text = text.replace(k, short_name(k))
        return text

    def link(ents) -> list[str]:
        ents = set(ents)
        return [x["id"] for x in gaps if x.get("id") and (ents & set(x.get("ents", [])) or
                any(re.search(rf"(?<![\w.]){re.escape(n)}(?![\w])", x["t"]) for n in ents if n))][:4]

    def add(kind, text, why, ents, s):
        out.append({"id": f"S-{len(out) + 1:02d}", "kind": kind, "t": sh(text), "why": sh(why), "ents": list(ents),
                    "h": link(ents), "s": list(s or [])[:2]})

    def named_states(text: str, states: list[str]) -> list[str]:
        return [x for x in states if re.search(rf"(?<![\w-]){re.escape(x)}(?![\w-])", text or "", re.I)]

    fsms = facts.get("fsm", [])
    main = max(fsms, key=lambda f: len(f["states"])) if fsms else None
    busy = [s["n"] for s in main["states"] if s["n"] != main.get("reset") and not is_error_state(s)] if main else []
    where_all = ", ".join(busy[:5]) or ("an operation in progress" if cyc else "each mode")

    # 1. every described transition, with the fields its event writes (often stated in other sections)
    if main:
        for t in main["tr"]:
            eff = _effects(facts, g, t)
            add("Transition coverage",
                f"From `{t['f']}`, make “{t.get('c') or '?'}” true; expect `{t['t']}`"
                + (f", and check: {'; '.join(eff[:6])}" if eff else "") + ". Check that nothing else changes.",
                "One directed test per described transition; " + ("the fields it writes are described in other sections."
                                                                  if eff else "the spec gives the condition but not the side effects."),
                [t["f"], t["t"]], t.get("s"))
    # 2. an event in a state where the spec gives no rule for it
    for m in fsms:
        for ev, have, miss in missing_events(m):
            add("Event in an undescribed state", f"Cause {ev} in {', '.join(f'`{x}`' for x in miss)}; check the resulting state and status.",
                f"Rules for {ev} were found only in {', '.join(have)}; confirm the expected result elsewhere in the spec or with its owner.",
                [ev, *miss], m.get("s", [])[:1])
    # 3. unexpected input in a state
    if main:
        cond_ins = defaultdict(set)
        for t in main["tr"]:
            for e in g["ents_in"](t.get("c", "")):
                if kinds.get(e) == "input":
                    cond_ins[e].add(t["f"])
        for sig, used in cond_ins.items():
            others = [s["n"] for s in main["states"] if s["n"] not in used and not is_error_state(s)]
            if others:
                add("Unexpected input in a state",
                    f"Assert `{sig}` while {main.get('name') or 'the FSM'} is in {', '.join(others[:5])} (where no transition uses it).",
                    f"`{sig}` only moves the FSM out of {', '.join(sorted(used))}; what it does elsewhere (ignored, queued, error) is not stated.",
                    [sig, *others[:2]], main["s"][:1])
    # 4. each error: make it happen, then remove each part of its condition (positive and negative tests)
    for e in facts.get("errors", []):
        det = (e.get("detect") or "").strip().rstrip(".")
        rep = e.get("report") or ""
        terms = [x.strip(" .") for x in re.split(r"\s*(?:\band\b|\bwhile\b|\bwith\b|\bwhen\b|\bwhere\b|[,;])\s*", det)
                 if len(x.strip(" .")) > 2]
        where = named_states(det, busy)
        text = (f"Make “{det or e['n']}” true" + (f" in {', '.join(where)}" if where else "")
                + f"; expect {('`' + rep + '`') if rep else 'the error to be reported (how is not stated)'}.")
        if len(terms) >= 2:
            text += f" Then make each part false in turn ({'; '.join(terms[:4])}) and expect no {rep or 'error'}."
        elif not where and busy:
            text += f" Repeat in {where_all}."
        add("Error condition", text,
            f"Reported via {rep or 'not stated'}; cleared by {e.get('clear') or 'not stated'}; recovery: {e.get('recover') or 'not stated'}.",
            [e["n"], *where[:2]], e.get("s"))
    # 5. stated priorities; pairwise rules that form an order (A > B, B > C, ...) become one scenario
    prio = list({(p["hi"], p["lo"]): p for p in facts.get("model_prio", []) if p.get("hi") and p.get("lo")}.values())
    nxt, below = {}, {p["lo"] for p in prio}
    for p in prio:
        nxt.setdefault(p["hi"], p)
    used = set()
    for p in prio:
        if p["hi"] in below:
            continue
        chain, src = [p["hi"]], []
        while chain[-1] in nxt and nxt[chain[-1]]["lo"] not in chain:
            src += nxt[chain[-1]].get("s") or []
            chain.append(nxt[chain[-1]]["lo"])
        if len(chain) >= 3:
            used |= set(zip(chain, chain[1:]))
            add("Priority", f"Make {', '.join(f'`{x}`' for x in chain)} all apply at once; expect the order {' > '.join(chain)}. "
                            "Remove the winner each time and check the next one wins.",
                "The order is stated as pairwise rules; the full sequence and what happens to the losers (kept pending, dropped) is easy to miss.",
                chain, src)
    for p in prio:
        if (p["hi"], p["lo"]) not in used:
            add("Priority", f"Make `{p['hi']}` and `{p['lo']}` apply at the same time; expect `{p['hi']}` to take precedence. "
                            f"Repeat {step} apart in both orders.",
                f"Stated rule: {p.get('t') or '-'}; the loser's side effects (status, pending flags) are rarely stated.",
                [p["hi"], p["lo"]], p.get("s"))
    # 6. configuration changed in the middle of an operation
    for f, k in kinds.items():
        if k != "control":
            continue
        reach = _walk(g, f, "down")
        hit = [n for n in reach if kinds.get(n) in ("state", "output", "status", "error")]
        if hit:
            p = reach[hit[0]]
            add("Configuration change during operation",
                f"Change `{f}` while in {where_all}; then change it back {step} later.",
                "It affects " + ", ".join(f"`{h}`" for h in hit[:4]) + f" (path: {path_text(f, p)}); the spec does not say what happens to an operation in progress.",
                [f, *hit[:3]], p[0]["s"] if p else [])
    # 7. competing events
    for m in fsms:
        by = defaultdict(list)
        for t in m["tr"]:
            if t["f"] != t["t"]:
                by[t["f"]].append(t)
        for st, ts in by.items():
            if len({t["t"] for t in ts}) >= 2:
                conds = [t.get("c") or "?" for t in ts]
                add("Competing events in one cycle" if cyc else "Competing events",
                    f"In `{st}`, make {' and '.join(conds[:3])} true at the same time; then {step} apart in both orders.",
                    f"{len(ts)} exits from {st}: " + "; ".join(f"{t['t']} when {t.get('c', '?')}" for t in ts) + ".",
                    [st, *[t["t"] for t in ts]], [i for t in ts for i in t.get("s", [])])
    # 8. hardware/software races on status
    for f, k in kinds.items():
        if k != "status":
            continue
        setters = [x for x in g["in"].get(f, []) if x["rel"] in ("sets", "asserts", "reports via", "clears", "related", "causes")
                   and kinds.get(x["a"]) not in ("control",)]  # software writes are not a hardware race
        if setters:
            src = setters[0]["a"]
            add("Hardware/software race",
                f"Read (and write, if writable) `{f}` " + (f"in exactly the cycle `{src}` updates it; repeat one cycle before and after."
                                                           if cyc else f"at the moment `{src}` updates it (for example in the same instruction, or with the update pending); then just before and just after."),
                f"`{f}` is changed by hardware ({src}) and accessed by software; the ordering is rarely specified.",
                [f, src], setters[0]["s"])
    # 9. what the spec leaves to the implementation becomes a configuration to test
    for x in gaps:
        if x.get("cat") == "undecided":
            add("Implementation choice", f"Run the affected tests once per allowed choice (smallest, largest, zero if allowed): {x['t'].split(': ', 1)[-1]}",
                "The spec leaves this to the implementation, so the test plan needs a configuration per choice and a checker that reads it.",
                x.get("ents", []), x["s"])
    # 10. register access basics
    for r in facts.get("registers", []):
        fl = [f for f in r.get("fields", []) if f.get("n")]
        if not fl:
            continue
        named = [f for f in fl if not RESERVED.match(f["n"])]
        acc = lambda f: (f.get("acc") or "").upper()
        ro = [f["n"] for f in named if acc(f) in ("RO", "R")]
        warl = [f["n"] for f in named if re.search(r"WARL|WLRL", acc(f) + " " + (f.get("d") or ""), re.I)]
        parts = [f"read every field after reset ({sum(bool(f.get('rst')) for f in named)} of {len(named)} reset values stated)",
                 "write all-ones then all-zeros and read back"]
        if ro:
            parts.append("check that read-only fields ignore writes: " + ", ".join(ro[:6]))
        if len(named) < len(fl):
            parts.append("check reserved bits read and write as stated")
        if warl:
            parts.append("write illegal values to WARL/WLRL fields and check a legal value reads back: " + ", ".join(warl[:6]))
        add("Register access", f"`{r['n']}`: " + "; ".join(parts) + ".",
            "Basic register checks; reset values and reserved-bit behaviour are the details most often left unstated.",
            [r["n"]], r.get("s") or next((f.get("s") for f in fl if f.get("s")), []))
    # 11. boundaries of stated capacities
    seen_b = set()
    for n, noun, src in facts.get("capacities", []):
        if (n, noun.lower()) in seen_b or not re.match(r"(entr|byte|word|beat|slot|request|packet|transaction|descriptor|element|item|frame|line|credit|outstanding)", noun, re.I):
            continue
        seen_b.add((n, noun.lower()))
        counters = [f"{r['n']}.{f['n']}" for r in facts.get("registers", []) for f in r.get("fields", [])
                    if f["msb"] is not None and f["msb"] > f["lsb"] and re.search(re.escape(noun[:5]), f.get("d", "") + " " + f["n"], re.I)]
        add("Boundary", f"Fill to {n - 1}, {n} and {n + 1} {noun}; drain from full; full and empty back to back"
            + (f"; read {', '.join(counters)} at each step." if counters else "."),
            f"The spec states a limit of {n} {noun}" + (f", and {', '.join(counters)} has to count it" if counters else "") + ".",
            counters + [noun], src)
    for x in facts.get("signals", []):
        if str(x.get("w", "")).isdigit() and int(x["w"]) >= 8 and x.get("dir") == "IN":
            add("Boundary", f"Drive `{x['n']}` with all-zeros, all-ones, walking-one and the top bit only.",
                f"{x['w']}-bit input: upper bits are where truncation bugs hide.", [x["n"]], x["s"])
    # 12. reset everywhere
    for m in fsms:
        add("Reset", f"Assert reset in every state of {m.get('name') or 'the FSM'} ({', '.join(s['n'] for s in m['states'][:6])})"
                     + (", including in the middle of a transfer; release it during a request." if cyc else "; check every register field's reset value afterwards."),
            f"Reset state: {m.get('reset') or 'not stated'}; " + ("outputs and data in flight after a mid-operation reset are rarely specified."
                                                                  if cyc else "which state is entered and which fields are reset is often left to the implementation."),
            [m.get("reset") or "", *[s["n"] for s in m["states"][:2]]], m["s"][:1])
    # 13. handshake stress
    names = {s["n"].lower(): s for s in facts.get("signals", [])}
    for s in facts.get("signals", []):
        mm = re.match(r"(.*?)(valid|vld|req)$", s["n"], re.I)
        if mm:
            p = names.get((mm.group(1) + {"valid": "ready", "vld": "rdy", "req": "ack"}[mm.group(2).lower()]).lower())
            if p:
                add("Handshake stress",
                    f"`{s['n']}`/`{p['n']}`: back-to-back; {p['n']} low for 1, 2 and many cycles; {s['n']} dropped before {p['n']}; "
                    f"{p['n']} high before {s['n']}; random gaps.",
                    "Covers every ordering of the two handshake signals the spec allows or leaves open.", [s["n"], p["n"]], s["s"])
    # 14. abort the main flow at each step
    if main and main.get("path") and len(main["path"]) > 2:
        ctrls = [f for f, k in kinds.items() if k == "control" and any(kinds.get(n) == "state" for n in _walk(g, f, "down"))]
        how = ["reset"] + [f"clearing `{c}`" for c in ctrls[:2]] + ([f"`{facts['errors'][0]['n']}`"] if facts.get("errors") else [])
        add("Abort the main flow",
            f"Run the main flow ({' → '.join(main['path'])}) and interrupt it at each step by {', '.join(how)}; then run it again.",
            "Recovery from an interrupted operation is where stale state and lost data appear.", main["path"][:3], main["s"][:1])
    return out


def _plain(t: str) -> str:
    return re.sub(r"[`\s]+", " ", t or "").strip().lower()


def mcqs(facts: dict) -> list[dict]:
    """Multiple-choice questions to test understanding of the spec. Every right answer is a cited fact that passed the
    final check ("chk" unset); the wrong options are other facts of the same kind, so they look plausible."""
    out: list[dict] = []
    ok = [x for x in facts.get("relations", []) if not x.get("chk") and (x.get("src") == "model" or x.get("conf") == "high")]

    def add(kind, q, right, wrong, s, why, cap, walk=None):
        h = int(hashlib.md5(q.encode()).hexdigest(), 16)
        r = _plain(right)  # an option that contains the answer (or is contained in it) would also be right
        pool = sorted({w for w in wrong if w and _plain(w) not in r and r not in _plain(w)})
        if len(pool) < 2 or sum(x["kind"] == kind for x in out) >= cap:
            return
        opts = [pool[(h + i) % len(pool)] for i in range(min(3, len(pool)))]
        k = h % (len(opts) + 1)
        opts.insert(k, right)
        out.append({"kind": kind, "q": q, "opts": opts, "ans": k, "why": why, "s": list(s or [])[:3],
                    **({"walk": walk} if walk else {})})

    # 1. state machines: one step, then two steps along the main path (a scenario)
    for m in facts.get("fsm", []):
        name, states = m.get("name") or "the state machine", [s["n"] if isinstance(s, dict) else s for s in m.get("states", [])]
        trs = [t for t in m.get("tr", []) if t.get("c") and not t.get("chk")]
        by = defaultdict(list)
        for t in trs:
            by[(t["f"], t["c"].lower())].append(t)
        uniq = [t for t in trs if len({x["t"] for x in by[(t["f"], t["c"].lower())]}) == 1]
        asked = set()
        for t in uniq:
            if (t["c"].lower(), t["t"]) in asked:  # "trap not delegated -> M-mode" from every mode is one question
                continue
            asked.add((t["c"].lower(), t["t"]))
            add("State machine", f"In **{name}**, it is in `{t['f']}` and this happens: {t['c']}. Which state is it in next?",
                f"`{t['t']}`", [f"`{s}`" for s in states], t.get("s"), f"`{t['f']}` → `{t['t']}` when {t['c']}.", 10,
                {"fsm": m.get("name"), "path": [t["f"], t["t"]], "tr": [t]})
        step = {(t["f"], t["t"]): t for t in uniq}
        p = m.get("path") or []
        for a, b, c in zip(p, p[1:], p[2:]):
            if (a, b) in step and (b, c) in step:
                t1, t2 = step[(a, b)], step[(b, c)]
                add("Scenario", f"In **{name}**, start in `{a}`. First: {t1['c']}. Then: {t2['c']}. Which state is it in now?",
                    f"`{c}`", [f"`{s}`" for s in states], (t1.get("s") or [])[:1] + (t2.get("s") or [])[:1],
                    f"`{a}` → `{b}` → `{c}`.", 5, {"fsm": m.get("name"), "path": [a, b, c], "tr": [t1, t2]})
    # 2. cause and effect: what an event or field does; what can raise an error
    eff = defaultdict(set)
    for x in ok:
        eff[x["a"]].add(x["b"])
    for x in ok:
        a, b = short_name(x["a"]), short_name(x["b"])
        when = f" (when {x['when']})" if x.get("when") and _plain(x["when"]) not in _plain(x["a"]) else ""
        add("Cause and effect", f"Which of these does `{a}`{when} do, according to the spec?", f"It {x['r']} `{b}`",
            [f"It {y['r']} `{short_name(y['b'])}`" for y in ok if y["b"] not in eff[x["a"]]], x.get("s"),
            f"`{a}` {x['r']} `{b}`{when}.", 10)
    causes = defaultdict(set)
    for x in ok:
        if re.search(r"exception|fault|error|illegal", x["b"], re.I):
            causes[x["b"]].add(x["a"])
    for x in ok:
        if x["a"] in causes.get(x["b"], ()) and not any(f"`{short_name(x['b'])}`?" in y["q"] for y in out):
            add("Error", f"Which of these can cause `{short_name(x['b'])}`?", f"`{short_name(x['a'])}`",
                [f"`{short_name(y['a'])}`" for y in ok if y["a"] not in causes[x["b"]]], x.get("s"),
                f"`{short_name(x['a'])}` {x['r']} `{short_name(x['b'])}`" + (f" when {x['when']}" if x.get("when") else "") + ".", 4)
    errs = [e for e in facts.get("errors", []) if e.get("report") and not e.get("chk")]
    for e in errs:
        add("Error", f"How is `{e['n']}` reported?", e["report"], [x["report"] for x in errs if x["report"] != e["report"]],
            e.get("s"), f"Detected when {e.get('detect') or 'not stated'}; reported by {e['report']}.", 8)
    # 3. priorities: a stated order of three or more, then single pairs
    # only real orderings ("VS CSRs take over supervisor CSRs" is not one), with names short enough to read as options
    prio = [p for p in facts.get("model_prio", []) if p.get("hi") and p.get("lo") and not p.get("chk")
            and max(len(p["hi"]), len(p["lo"])) <= 60 and re.search(r"priorit|precedence|higher|lower|first|before|wins", p.get("t", ""), re.I)]
    nxt, in_chain = {p["hi"]: p for p in prio}, set()
    for p in prio:
        chain = [p["hi"]]
        while chain[-1] in nxt and nxt[chain[-1]]["lo"] not in chain:
            chain.append(nxt[chain[-1]]["lo"])
        if len(chain) >= 3 and p["hi"] not in {q["lo"] for q in prio}:
            in_chain |= set(zip(chain, chain[1:]))
            sw = lambda i: chain[:i] + [chain[i + 1], chain[i]] + chain[i + 2:]  # noqa: E731
            add("Priority", f"All of {', '.join(f'`{c}`' for c in sorted(chain))} apply at once. In what order are they "
                "handled (highest first)?", " > ".join(chain), [" > ".join(o) for o in (sw(0), sw(len(chain) - 2), chain[::-1])],
                p.get("s"), "Stated order: " + " > ".join(chain) + ".", 4)
    for p in [p for p in prio if (p["hi"], p["lo"]) not in in_chain]:
        add("Priority", f"`{p['hi']}` and `{p['lo']}` both apply. Which one wins?", f"`{p['hi']}`",
            [f"`{p['lo']}`", "Neither: the spec gives no order"], p.get("s"), p.get("t") or f"`{p['hi']}` before `{p['lo']}`.", 6)
    # 4. registers and signals: bit positions, access, direction and width
    accs = sorted({f["acc"] for r in facts.get("registers", []) for f in r.get("fields", []) if f.get("acc")})
    for r in facts.get("registers", []):
        fs = [f for f in r.get("fields", []) if not RESERVED.match(f["n"]) and isinstance(f.get("msb"), int)]
        if len({f["n"] for f in fs}) != len(fs) or len(fs) < 3:
            continue
        bits = lambda f: f"[{f['msb']}]" if f["msb"] == f["lsb"] else f"[{f['msb']}:{f['lsb']}]"  # noqa: E731
        reg = short_name(f"{r['n']}.x")[:-2]
        for f in fs[:2]:
            add("Register", f"Which bits of `{reg}` hold `{f['n']}`?", bits(f), [bits(g) for g in fs if g is not f],
                r.get("s"), f"`{reg}.{f['n']}` is bits {bits(f)}.", 10)
        for f in [f for f in fs if f.get("acc")][:1]:
            add("Register", f"What access does `{reg}.{f['n']}` have?", f["acc"], accs, r.get("s"),
                f"`{reg}.{f['n']}` is {f['acc']}.", 5)
    sigs = [s for s in facts.get("signals", []) if s.get("dir") and s.get("w")]
    combos = {f"{s['dir']}, {s['w']} bit(s)" for s in sigs} | {f"{d}, {s['w']} bit(s)" for s in sigs for d in ("IN", "OUT")}
    for s in sigs:
        add("Interface", f"What are the direction and width of `{s['n']}`?", f"{s['dir']}, {s['w']} bit(s)", combos,
            s.get("s"), f"`{s['n']}`: {s['dir']}, {s['w']} bit(s).", 4)
    for i, x in enumerate(out, 1):
        x["id"] = f"Q-{i:02d}"
    return out
