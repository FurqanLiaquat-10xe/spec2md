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

from .diagrams import CLOCK_RX, RESET_RX, is_error_state

CTRL_KINDS = ("control",)
SINK_KINDS = ("output", "status")


def _rx(name: str) -> re.Pattern:
    return re.compile(rf"(?<![\w.]){re.escape(name)}(?![\w]|\.\w)", re.I)


def gap_key(g: dict) -> str:
    """Stable ID for a finding across runs (the H-nn numbers can change)."""
    text = re.sub(r"\W+", " ", g["t"].lower()).strip()
    return hashlib.sha1(f"{g['cat']}|{text}".encode()).hexdigest()[:10]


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
    # when does a register write take effect?
    for e in g["edges"]:
        if kinds.get(e["a"]) == "control" and e["rel"] not in ("transition",) and not e.get("cyc"):
            fld = re.escape(e["a"].split(".")[-1])
            if not re.search(rf"\b{fld}\b[^.]*\b(immediately|next cycle|same cycle|\d+ cycles?|takes effect|after the current|at the end of)", alltext):
                say("latency", "medium",
                    f"When a write to `{e['a']}` takes effect on `{e['b']}` is not stated (same cycle, next cycle, after the current transaction?).",
                    f"How many cycles after a write to {e['a']} does {e['b']} change, and does an operation in progress finish first?",
                    e["s"], [e["a"], e["b"]],
                    scen=f"Write {e['a']} and measure the cycle {e['b']} reacts; repeat while an operation is in progress and when idle.")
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
    out: list[dict] = []

    def link(ents) -> list[str]:
        ents = set(ents)
        return [x["id"] for x in gaps if x.get("id") and (ents & set(x.get("ents", [])) or
                any(re.search(rf"(?<![\w.]){re.escape(n)}(?![\w])", x["t"]) for n in ents))][:4]

    def add(kind, text, why, ents, s):
        out.append({"id": f"S-{len(out) + 1:02d}", "kind": kind, "t": text, "why": why, "ents": list(ents),
                    "h": link(ents), "s": list(s or [])[:2]})

    fsms = facts.get("fsm", [])
    main = max(fsms, key=lambda f: len(f["states"])) if fsms else None
    busy = [s["n"] for s in main["states"] if s["n"] != main.get("reset") and not is_error_state(s)] if main else []

    # 1. configuration changed in the middle of an operation
    for f, k in kinds.items():
        if k != "control":
            continue
        reach = _walk(g, f, "down")
        hit = [n for n in reach if kinds.get(n) in ("state", "output", "status", "error")]
        if hit:
            p = reach[hit[0]]
            states = busy[:4] or ["an operation in progress"]
            add("Configuration change during operation",
                f"Change `{f}` while the design is in {', '.join(states)}; also back to its old value one cycle later.",
                "It affects " + ", ".join(f"`{h}`" for h in hit[:4]) + f" (path: {path_text(f, p)}); the spec does not say what happens to an operation in progress.",
                [f, *hit[:3]], p[0]["s"] if p else [])
    # 2. unexpected input in a state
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
    # 3. competing events in one cycle
    for m in fsms:
        by = defaultdict(list)
        for t in m["tr"]:
            if t["f"] != t["t"]:
                by[t["f"]].append(t)
        for st, ts in by.items():
            if len({t["t"] for t in ts}) >= 2:
                conds = [t.get("c") or "?" for t in ts]
                add("Competing events in one cycle",
                    f"In `{st}`, make {' and '.join(conds[:3])} true in the same cycle; then one cycle apart in both orders.",
                    f"{len(ts)} exits from {st}: " + "; ".join(f"{t['t']} when {t.get('c', '?')}" for t in ts) + ".",
                    [st, *[t["t"] for t in ts]], [i for t in ts for i in t.get("s", [])])
    # 4. each error in each state where it can happen
    for e in facts.get("errors", []):
        where = [st for st in busy if re.search(re.escape(st), e.get("detect", "") or "", re.I)] or busy[:4]
        add("Error injection",
            f"Cause `{e['n']}` in {', '.join(where) or 'every state'}; also together with the normal exit of that state, "
            "and again right after recovery.",
            f"Reported via {e.get('report') or 'not stated'}; cleared by {e.get('clear') or 'not stated'}; recovery: {e.get('recover') or 'not stated'}.",
            [e["n"], *where[:2]], e.get("s"))
    # 5. hardware/software races on status
    for f, k in kinds.items():
        if k != "status":
            continue
        setters = [x for x in g["in"].get(f, []) if x["rel"] in ("sets", "asserts", "reports via", "clears", "related", "causes")
                   and kinds.get(x["a"]) not in ("control",)]  # software writes are not a hardware race
        if setters:
            src = setters[0]["a"]
            add("Hardware/software race",
                f"Read (and clear, if writable) `{f}` in exactly the cycle `{src}` updates it; repeat one cycle before and after.",
                f"`{f}` is changed by hardware ({src}) and accessed by software; same-cycle ordering is rarely specified.",
                [f, src], setters[0]["s"])
    # 6. boundaries
    seen_b = set()
    for n, noun, src in facts.get("capacities", []):
        if (n, noun.lower()) in seen_b:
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
    # 7. reset everywhere
    for m in fsms:
        add("Reset", f"Assert reset in every state of {m.get('name') or 'the FSM'} ({', '.join(s['n'] for s in m['states'][:6])}), "
                     "including in the middle of a transfer; release it during a request.",
            f"Reset state: {m.get('reset') or 'not stated'}; outputs and data in flight after a mid-operation reset are rarely specified.",
            [m.get("reset") or "", *[s["n"] for s in m["states"][:2]]], m["s"][:1])
    # 8. handshake stress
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
    # 9. abort the main flow at each step
    if main and main.get("path") and len(main["path"]) > 2:
        ctrls = [f for f, k in kinds.items() if k == "control" and any(kinds.get(n) == "state" for n in _walk(g, f, "down"))]
        how = ["reset"] + [f"clearing `{c}`" for c in ctrls[:2]] + ([f"`{facts['errors'][0]['n']}`"] if facts.get("errors") else [])
        add("Abort the main flow",
            f"Run the main flow ({' → '.join(main['path'])}) and interrupt it at each step by {', '.join(how)}; then run it again.",
            "Recovery from an interrupted operation is where stale state and lost data appear.", main["path"][:3], main["s"][:1])
    return out
