"""Stage 3: token-lean semantic extraction.

How tokens are saved:
1. Tables already understood (signals, registers, glossary) are never sent.
2. Sections are routed by keyword score; sections with nothing to extract
   (legal text, revision history, ...) are never sent.
3. Each chunk is sent once with only the schemas of the domains it matched,
   instead of once per domain.
4. The model cites line IDs ("s":[12,13]) instead of quoting text.
5. Short keys in the JSON schema, minified answers, temperature 0.
6. A hard input-token budget; the highest-scoring chunks win.
7. Answers are cached by content hash: re-runs cost 0 tokens.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

from .ir import SpecDoc
from .llm import Provider, QuotaExhausted, est_tokens, parse_json

DOMAIN_KEYS = {
    "intent": ["purpose", "overview", "introduction", "feature", "goal", "use case", "scope", "application",
               "summary", "intended", "designed to", "responsible for"],
    "arch": ["block diagram", "architecture", "module", "sub-block", "submodule", "datapath", "data path",
             "fifo", "memory", "buffer", "clock domain", "top level", "top-level", "hierarchy", "consists of",
             "contains", "interface"],
    "fsm": ["state machine", "fsm", "state", "transition", "next state", "goes to", "moves to", "idle",
            "privilege mode", "trap into", "traps into", "taken into", "return to", "returns to"],
    "timing": ["cycle", "latency", "handshake", "valid", "ready", "timing", "waveform", "rising edge",
               "asserted", "deasserted", "pipeline", "back-to-back", "throughput", "clock edge"],
    "unhappy": ["reset", "stall", "backpressure", "back-pressure", "full", "empty", "overflow", "underflow",
                "error", "timeout", "illegal", "abort", "retry", "recover", "cdc", "synchroni",
                "clock domain crossing", "metastab", "flush"],
    "signals": ["port", "signal", "input", "output", "pin"],
    "rel": ["shall", "must", "when ", "if ", "sets", "clears", "asserted", "enable", "priority", "precedence",
            "error", "interrupt", "irq", "status", "register", "cycle", "after", "only", "until", "unless"],
}

SCHEMA = {
    "intent": '"tldr":"3-4 plain sentences: what it is, what goes in, what comes out, why it exists",'
              '"purpose":[{"t":"","s":[]}],"uses":[{"t":"","s":[]}],"constraints":[{"t":"","s":[]}]',
    "arch": '"blocks":[{"n":"block name","d":"role in <=12 words","s":[]}],'
            '"links":[{"f":"from block","t":"to block","l":"what flows","k":"data|ctrl","s":[]}],'
            '"clocks":[{"n":"","d":"","s":[]}],'
            '"ports":[{"b":"block","sig":["external signals this block drives or receives"],"s":[]}],'
            '"flow":["blocks/endpoints in order for the main transaction"]',
    "fsm": '"fsm":[{"name":"","reset":"reset state","states":[{"n":"state, or operating/privilege mode","d":"","s":[]}],'
           '"tr":[{"f":"from","t":"to (a listed state; if it depends on saved bits, one entry per possible target)","c":"condition or event (trap, return instruction)","s":[]}],"path":["most common state sequence"]}]',
    "timing": '"timing":[{"name":"transaction","d":"one line","s":[],'
              '"sig":[{"n":"signal","w":"WaveDrom wave e.g. p.... or 01..0 or x=.x","data":["labels for = slots"]}]}]',
    "unhappy": '"unhappy":[{"topic":"reset|backpressure|error|cdc","t":"what the spec says","s":[]}]',
    "signals": '"signals":[{"n":"","dir":"IN|OUT|INOUT","w":"width as stated","clk":"","rst":"","d":"","s":[]}]',
    "rel": '"rel":[{"a":"signal/register.field/state/event","r":"sets|clears|enables|disables|blocks|causes|requires|precedes|overrides",'
           '"b":"same kinds","when":"condition","cyc":"cycles if stated","s":[]}],'
           '"prio":[{"hi":"what wins","lo":"what loses","t":"rule as stated","s":[]}],'
           '"err":[{"n":"error condition","detect":"how detected","report":"status bit/irq","clear":"how cleared","recover":"how recovered","s":[]}]',
}
ISSUES = ('"issues":[{"k":"AMBIGUITY|MISSING|CONTRADICTION","topic":"reset|backpressure|error|cdc|timing|other",'
          '"t":"what is unclear","q":"question to ask the spec owner","s":[]}]')

SYSTEM = ("You extract facts from an excerpt of a hardware/technical specification. Each excerpt line starts "
          "with its ID in brackets. Use only the excerpt. Every item cites its line IDs in \"s\". Never guess "
          "widths, cycle counts, values or states; when the excerpt leaves something important unstated or "
          "contradicts itself, add an issue instead. A line \"(table: ... already extracted)\" stands for a table the "
          "tool parsed separately, and figures are shown separately: never report their contents as missing. "
          "Blocks are hardware or software units, not registers, fields or commands. "
          "Omit empty lists. Reply with one minified JSON object only.")


@dataclass
class Chunk:
    secs: list[int]
    lines: list[int]
    text: str
    domains: set[str]
    score: float
    tokens: int = 0


@dataclass
class Plan:
    chunks: list[Chunk] = field(default_factory=list)
    skipped: list[Chunk] = field(default_factory=list)
    total_tokens: int = 0


def _score(text: str, title: str) -> dict[str, float]:
    low, tl = text.lower(), title.lower()
    out = {}
    for dom, keys in DOMAIN_KEYS.items():
        hits = sum(low.count(k) for k in keys)
        head = sum(k in tl for k in keys)
        out[dom] = hits * 1000 / max(len(low), 300) + 6 * head
    # Operating modes switched by traps/returns (CPU privilege modes) are an FSM even if "state" is never said.
    modes = len(re.findall(r"\b\w+-mode\b", low)) >= 5 and (re.search(r"\b(trap|return)", low) or "mode" in tl)
    if low.count("state") < 2 and not modes:
        out["fsm"] = 0
    return out


def plan(doc: SpecDoc, table_kinds: dict, need_signals: bool, chunk_tokens: int = 3000,
         budget: int = 60000) -> Plan:
    handled = {t.id: t for t in doc.tables if table_kinds.get(t.id) in {"signals", "regmap", "fields", "glossary"}}
    handled_lines = {lid for t in handled.values() for lid in t.line_ids}
    first_row = {t.line_ids[0]: t for t in handled.values()}
    units = []
    first_content = None
    for sec in doc.sections:
        lines = [l for l in doc.lines if l.sec == sec.idx]
        body = []
        ids = []
        for l in lines:
            if l.id in first_row:
                t = first_row[l.id]
                body.append(f"(table: {len(t.rows)} {table_kinds[t.id]} rows, already extracted)")
            elif l.id not in handled_lines:
                body.append(f"[{l.id}] {l.text}")
                ids.append(l.id)
        text = "\n".join(body)
        if not ids or len(text) < 40:
            continue
        sc = _score(text, sec.title)
        if not need_signals:
            sc["signals"] = 0
        # Strong topics pick the schemas; a section with only weak hits (long prose dilutes the density)
        # is still sent with those, and the budget below decides by score instead of a hard cut.
        doms = {d for d, v in sc.items() if v >= 3} or {d for d, v in sc.items() if v >= 1}
        if first_content is None and sec.idx > 0:
            first_content = sec.idx
            doms.add("intent")
        if re.search(r"revision|history|legal|copyright|trademark|disclaimer|table of contents|contents", sec.title, re.I):
            doms = set()
        units.append(Chunk([sec.idx], ids, text, doms, max(sc.values()) + (50 if "intent" in doms else 0),
                           est_tokens(text)))

    # Split oversized units, then pack neighbours with matching domains.
    packed: list[Chunk] = []
    for u in units:
        pieces = [u]
        if u.tokens > chunk_tokens:
            pieces, cur = [], []
            for ln in u.text.split("\n"):
                cur.append(ln)
                if est_tokens("\n".join(cur)) >= chunk_tokens:
                    pieces.append(cur)
                    cur = []
            if cur:
                pieces.append(cur)
            pieces = [Chunk(u.secs, [int(m) for m in re.findall(r"^\[(\d+)\]", "\n".join(p), re.M)],
                            "\n".join(p), u.domains, u.score, est_tokens("\n".join(p))) for p in pieces]
        for p in pieces:
            prev = packed[-1] if packed else None
            if prev and p.domains and prev.domains and prev.tokens + p.tokens <= chunk_tokens:
                prev.secs += [s for s in p.secs if s not in prev.secs]
                prev.lines += p.lines
                prev.text += "\n" + p.text
                prev.domains |= p.domains
                prev.score = max(prev.score, p.score)
                prev.tokens += p.tokens
            else:
                packed.append(p)

    pl = Plan()
    candidates = [c for c in packed if c.domains]
    pl.skipped = [c for c in packed if not c.domains]
    chosen, used = set(), 0
    for c in sorted(candidates, key=lambda c: -c.score):
        cost = c.tokens + 350
        if used + cost <= budget:
            chosen.add(id(c))
            used += cost
        else:
            pl.skipped.append(c)
    pl.chunks = [c for c in candidates if id(c) in chosen]
    pl.total_tokens = used
    return pl


def _prompt(doc: SpecDoc, c: Chunk, hint: str = "") -> tuple[str, int]:
    order = [d for d in ("intent", "arch", "fsm", "timing", "unhappy", "signals", "rel") if d in c.domains]
    keys = ",".join(SCHEMA[d] for d in order) + ("" if hint else "," + ISSUES)  # a follow-up only fills gaps
    user = (f"Spec: {doc.title}\nReturn JSON {{{keys}}}\n{hint}"
            "WaveDrom waves: p=clock, 0/1 levels, .=hold, x=unknown, ==data; all waves of one diagram equal length.\n"
            f"EXCERPT:\n{c.text}")
    return user, min(3000, 300 + 450 * len(order))


def run(doc: SpecDoc, facts: dict, provider: Provider, pl: Plan, log=print) -> dict:
    llm = {"tldr": "", "purpose": [], "uses": [], "constraints": [], "blocks": [], "links": [], "clocks": [],
           "fsm": [], "timing": [], "unhappy": [], "signals": [], "issues": [], "pending": [], "events": [],
           "rel": [], "prio": [], "err": [], "ports": [], "flow": []}
    dropped = 0

    def ask(c: Chunk, user: str, max_out: int, tag: str) -> None:
        nonlocal dropped
        if llm["pending"]:  # quota gone: everything after is pending
            llm["pending"].append(c.secs)
            return
        try:
            reply = provider.ask(SYSTEM, user, max_out, tag=tag)
            try:
                data = parse_json(reply)
            except ValueError:
                reply = provider.ask(SYSTEM, user + "\nYour previous reply was not valid JSON. Reply with the JSON object only.", max_out, tag=tag + " (retry)")
                data = parse_json(reply)
        except QuotaExhausted as e:
            log(f"    ! {e}")
            llm["pending"].append(c.secs)
            llm["events"].append(str(e))
            return
        except Exception as e:  # noqa: BLE001 - one bad chunk must not kill the run...
            if any(f"HTTP {code}" in str(e) for code in (401, 402, 403, 404)):
                raise SystemExit(str(e))  # ...but a bad key, plan or model name will fail every chunk
            log(f"    ! skipped: {e}")
            return
        dropped += _verify_merge(doc, c, data, llm)

    for i, c in enumerate(pl.chunks, 1):
        user, max_out = _prompt(doc, c)
        secs = ", ".join(doc.sections[s].label for s in c.secs[:4])
        if not llm["pending"]:
            log(f"  [{i}/{len(pl.chunks)}] {secs} -> {','.join(sorted(c.domains))} (~{c.tokens} tok)")
        ask(c, user, max_out, secs)

    # Transitions are often described where the word "state" never appears (e.g. a "Run Control" section),
    # so those chunks were not asked for FSMs. Re-ask the ones that name 2+ states of an FSM already found.
    for m in list(llm["fsm"]):
        names = sorted({st["n"] for st in m["states"] if len(st["n"]) >= 3})
        hits = [(n, c) for c in pl.chunks if "fsm" not in c.domains
                and (n := sum(bool(re.search(rf"\b{re.escape(x)}\b", c.text, re.I)) for x in names)) >= 2]
        # ponytail: at most 3 extra calls per FSM, outside --budget; ranked by state-name hits.
        for _, c in sorted(hits, key=lambda h: -h[0])[:3]:
            fc = Chunk(c.secs, c.lines, c.text, {"fsm"}, c.score, c.tokens)
            hint = (f"FSM \"{m.get('name')}\" has states {', '.join(names)}. Use that name and these exact state "
                    "names; add only the transitions and states this excerpt describes.\n")
            user, max_out = _prompt(doc, fc, hint)
            secs = ", ".join(doc.sections[s].label for s in c.secs[:4])
            log(f"  [fsm+] {secs} -> transitions of {m.get('name')} (~{c.tokens} tok)")
            ask(fc, user, max_out, secs + " fsm+")
    llm["dropped"] = dropped
    llm["events"] = getattr(provider, "events", []) + llm["events"]
    return llm


def _ids(item: dict, valid: set[int]) -> list[int]:
    out = []
    for v in item.get("s") or []:
        try:
            v = int(v)
        except (TypeError, ValueError):
            continue
        if v in valid:
            out.append(v)
    return out


def _cited_text(doc: SpecDoc, ids: list[int]) -> str:
    return " ".join(doc.lines[i].text for i in ids).lower()


WORDNUM = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "single": "1", "next": "1"}


def _cyc_ok(cyc: str, cited: str) -> bool:
    nums = re.findall(r"\d+", cyc)
    words = {v for k, v in WORDNUM.items() if re.search(rf"\b{k}\b", cited)}
    return all(n in cited or n in words for n in nums)


def _verify_merge(doc: SpecDoc, c: Chunk, d: dict, llm: dict) -> int:
    """Keep only items whose citations point into this chunk; check numbers against cited text."""
    valid = set(c.lines)
    chunk_low = c.text.lower()
    dropped = 0

    def ok(item) -> bool:
        nonlocal dropped
        if not isinstance(item, dict):
            dropped += 1
            return False
        ids = _ids(item, valid)
        if not ids:
            dropped += 1
            return False
        item["s"] = ids
        return True

    if isinstance(d.get("tldr"), str) and not llm["tldr"]:
        llm["tldr"] = d["tldr"].strip()
    for key in ("purpose", "uses", "constraints", "clocks", "unhappy", "issues"):
        for it in d.get(key) or []:
            if ok(it) and (it.get("t") or it.get("n")):
                llm[key].append(it)
    for b in d.get("blocks") or []:
        if ok(b) and b.get("n") and b["n"].lower() in chunk_low:
            llm["blocks"].append(b)
    for ln in d.get("links") or []:
        if ok(ln) and ln.get("f") and ln.get("t"):
            llm["links"].append(ln)
    for r in d.get("rel") or []:
        if ok(r) and r.get("a") and r.get("b") and str(r["a"]).split(".")[-1].lower() in chunk_low \
                and str(r["b"]).split(".")[-1].lower() in chunk_low:
            cyc = str(r.get("cyc") or "")
            if cyc and not _cyc_ok(cyc, _cited_text(doc, r["s"])):
                r["cyc"] = ""
            llm["rel"].append(r)
    for x in d.get("prio") or []:
        if ok(x) and (x.get("t") or x.get("hi")):
            llm["prio"].append(x)
    for x in d.get("err") or []:
        if ok(x) and x.get("n"):
            llm["err"].append(x)
    for x in d.get("ports") or []:
        if ok(x) and x.get("b") and isinstance(x.get("sig"), list):
            x["sig"] = [g for g in x["sig"] if isinstance(g, str) and g.lower() in chunk_low]
            llm["ports"].append(x)
    if isinstance(d.get("flow"), list) and not llm["flow"]:
        fl = [str(b) for b in d["flow"] if str(b).lower() in chunk_low]
        if len(fl) >= 2:
            llm["flow"] = fl
    for s in d.get("signals") or []:
        if ok(s) and s.get("n") and s["n"].lower() in chunk_low:
            w = str(s.get("w", ""))
            nums = re.findall(r"\d+", w)
            if nums and not all(n in _cited_text(doc, s["s"]) for n in nums):
                llm["issues"].append({"k": "MISSING", "topic": "other", "t": f"Width of {s['n']} is not stated where it is described.",
                                      "q": f"What is the width of {s['n']}?", "s": s["s"]})
                s["w"] = "?"
            s["o"] = "model"
            llm["signals"].append(s)
    for f in d.get("fsm") or []:
        if not isinstance(f, dict):
            continue
        states = [st for st in f.get("states") or [] if isinstance(st, dict) and st.get("n")
                  and (st["n"].lower() in chunk_low or st["n"].lower().replace("_", " ") in chunk_low)]
        for st in states:
            st["s"] = _ids(st, valid)
        names = {st["n"] for st in states}
        trs = [t for t in f.get("tr") or [] if isinstance(t, dict) and t.get("f") in names and t.get("t") in names]
        for t in trs:
            t["s"] = _ids(t, valid)
        if len(states) < 2:
            dropped += 1
            continue
        f["states"], f["tr"] = states, trs
        f["path"] = [p for p in f.get("path") or [] if p in names]
        if f.get("reset") not in names:
            f["reset"] = ""
        f["s"] = sorted({i for st in states for i in st["s"]} | {i for t in trs for i in t["s"]})
        llm["fsm"].append(f)
    for t in d.get("timing") or []:
        if ok(t) and isinstance(t.get("sig"), list):
            t["sig"] = [s for s in t["sig"] if isinstance(s, dict) and s.get("n") and isinstance(s.get("w"), str)
                        and (s["n"].lower() in chunk_low or s["n"].lower() in {"clk", "clock"})]
            if len(t["sig"]) >= 2:
                llm["timing"].append(t)
            else:
                dropped += 1
    return dropped


def _cycle(m: dict) -> list[str]:
    """Main path when the spec gives none: the longest loop from the start state (else the longest walk).
    ponytail: exhaustive search, fine for the <=12 states an FSM has; skipped above that."""
    nxt = defaultdict(list)
    for t in m["tr"]:
        if t["f"] != t["t"]:
            nxt[t["f"]].append(t["t"])
    if len(m["states"]) > 12 or not nxt:
        return []
    start = m.get("reset") or max(nxt, key=lambda n: len(nxt[n]))
    best = [start]

    def go(path):
        nonlocal best
        for n in nxt[path[-1]]:
            if n == start and len(path) > 1 and (best[-1] != start or len(path) + 1 > len(best)):
                best = path + [start]
            elif n not in path:
                go(path + [n])
        if best[-1] != start and len(path) > len(best):
            best = path
    go([start])
    return best if len(best) > 1 else []


def merge(det: dict, llm: dict) -> dict:
    """Combine deterministic and model facts; flag conflicts as contradictions."""
    f = dict(det)
    f.update({k: v for k, v in llm.items() if k not in {"signals", "rel", "prio", "err"}})
    f["model_rel"], f["model_prio"], f["model_errors"] = llm.get("rel", []), llm.get("prio", []), llm.get("err", [])
    issues = f.setdefault("issues", [])

    def dedupe(items, key):
        seen, out = set(), []
        for it in items:
            k = key(it)
            if k not in seen:
                seen.add(k)
                out.append(it)
        return out

    for k in ("purpose", "uses", "constraints", "unhappy", "issues", "clocks"):
        f[k] = dedupe(f.get(k, []), lambda it: (it.get("t") or it.get("n") or "").strip().lower())
    _merge_blocks(f)

    # "M-mode" and "M" are one state; FSMs with the same name, or mostly the same states, are merged.
    canon: dict[str, str] = {}
    for m in f.get("fsm", []):
        ren = {st["n"]: canon.setdefault(re.sub(r"[-\s]mode$", "", st["n"].strip().lower()), st["n"]) for st in m["states"]}
        for st in m["states"]:
            st["n"] = ren[st["n"]]
        m["states"] = list({st["n"]: st for st in reversed(m["states"])}.values())[::-1]
        for t in m["tr"]:
            t["f"], t["t"] = ren.get(t["f"], t["f"]), ren.get(t["t"], t["t"])
        m["path"] = [ren.get(x, x) for x in m.get("path") or []]
        m["reset"] = ren.get(m.get("reset"), m.get("reset") or "")
    fsms: dict[str, dict] = {}
    for m in f.get("fsm", []):
        key = re.sub(r"s$", "", (m.get("name") or "FSM").strip().lower())
        sts = {s["n"] for s in m["states"]}
        key = next((k for k, a in fsms.items() if len(sts & {s["n"] for s in a["states"]}) >= max(2, 0.6 * len(sts))), key)
        if key not in fsms:
            fsms[key] = m
            continue
        a = fsms[key]
        names = {s["n"] for s in a["states"]}
        a["states"] += [s for s in m["states"] if s["n"] not in names]
        have = {(t["f"], t["t"], t.get("c", "")) for t in a["tr"]}
        a["tr"] += [t for t in m["tr"] if (t["f"], t["t"], t.get("c", "")) not in have]
        if m.get("reset") and a.get("reset") and m["reset"] != a["reset"]:
            issues.append({"k": "CONTRADICTION", "topic": "reset", "t": f"{a.get('name')}: reset state given as both {a['reset']} and {m['reset']}.",
                           "q": f"Which is the reset state of {a.get('name')}?", "s": a["s"][:1] + m["s"][:1]})
        a["reset"] = a.get("reset") or m.get("reset")
        a["path"] = a.get("path") or m.get("path")
        a["s"] = sorted(set(a["s"]) | set(m["s"]))
    # Several chunks describe the same move in their own words: one edge per state pair. The first wording
    # stays the condition (diagrams, walkthrough and scenarios quote it); the others are kept in "alt".
    for m in fsms.values():
        pairs: dict[tuple, dict] = {}
        for t in m["tr"]:
            k = (t["f"], t["t"])
            if k not in pairs:
                pairs[k] = {**t, "s": list(t.get("s") or [])}
                continue
            e = pairs[k]
            if not e.get("c"):
                e["c"] = t.get("c", "")
            elif t.get("c") and t["c"].lower() != e["c"].lower() and t["c"] not in e.setdefault("alt", []):
                e["alt"].append(t["c"])
            e["s"] += [i for i in t.get("s") or [] if i not in e["s"]]
        m["tr"] = list(pairs.values())
        if len(m.get("path") or []) < 2:
            m["path"] = _cycle(m)
    f["fsm"] = list(fsms.values())

    # Signals: tables win; model-found signals fill gaps; width conflicts are flagged.
    by = {s["n"].lower(): s for s in f.get("signals", [])}
    for s in llm.get("signals", []):
        cur = by.get(s["n"].lower())
        if cur is None:
            s.setdefault("g", "")
            for k in ("dir", "w", "clk", "rst", "d"):
                s[k] = str(s.get(k) or "")
            by[s["n"].lower()] = s
            f["signals"].append(s)
        elif s.get("w") and s["w"] != "?" and cur.get("w") and s["w"] != cur["w"]:
            issues.append({"k": "CONTRADICTION", "topic": "other", "t": f"{s['n']}: width {cur['w']} in the table but {s['w']} in the text.",
                           "q": f"What is the correct width of {s['n']}?", "s": cur["s"][:1] + s["s"][:1]})
    for s in f["signals"]:
        if not s.get("g"):
            s["g"] = "Other"
    # Names of states, registers, fields and blocks are not undefined acronyms.
    names = {st["n"].lower() for m in f["fsm"] for st in m["states"]}
    names |= {r["n"].lower() for r in f.get("registers", [])}
    names |= {x["n"].lower() for r in f.get("registers", []) for x in r.get("fields", [])}
    names |= {b["n"].lower() for b in f.get("blocks", [])}
    f["undefined_acronyms"] = [a for a in f.get("undefined_acronyms", []) if a["term"].lower() not in names]
    return f


def _merge_blocks(f: dict) -> None:
    """Each chunk names blocks on its own: fold aliases ("DM" = "Debug Module (DM)", "DMI bus" = "DMI",
    "Harts" = "Hart", "Debug Module Interface" = "DMI") into the first name seen, and keep registers
    and commands out of the block diagram."""
    regs = {n.lower() for r in f.get("registers", []) for n in [r["n"], *re.findall(r"\(([^(),]+)", r["n"])]}
    stems = {re.sub(r"[\d\s\-–.]+$", "", r) for r in regs}  # "confstrptr0-3" is a register range

    def keys(name: str) -> set[str]:
        n = name.strip().lower()
        words = re.sub(r"\s*\([^)]*\)", "", n).split()  # initials before the suffix goes: "Debug Module" = "DM"
        base = re.sub(r"s$", "", re.sub(r"\s+(block|module|unit|bus)$", "", " ".join(words)))
        initials = {"".join(w[0] for w in words)} if len(words) >= 2 else set()
        return {base, *initials, *(re.sub(r"s$", "", a) for a in re.findall(r"\(([a-z0-9 ]+)\)", n))}

    def not_block(name: str) -> bool:
        n = name.strip().lower()
        return n in regs or re.sub(r"[\d\s\-–.]+$", "", n) in stems or bool(re.search(r"\b(registers?|commands?|fields?)\b", n))

    canon: dict[str, str] = {}
    blocks = []
    for b in f.get("blocks", []):
        if not_block(b["n"]):
            continue
        hit = next((canon[k] for k in keys(b["n"]) if k in canon), None)
        if hit is None:
            blocks.append(b)
            hit = b["n"]
        for k in keys(b["n"]):
            canon.setdefault(k, hit)
    def canon_of(name: str) -> str:
        hit = next((canon[k] for k in keys(name) if k in canon), None)
        if hit:
            return hit
        # A shortened name: "G-stage translation" is the block "G-stage address translation" if only one fits.
        words = set(name.lower().split())
        fits = [b["n"] for b in blocks if len(words) >= 2 and words <= set(b["n"].lower().split())]
        return fits[0] if len(fits) == 1 else name

    for p in f.get("ports", []):
        p["b"] = canon_of(p["b"])
    if f.get("flow"):
        f["flow"] = [canon_of(x) for x in f["flow"]]
    links, seen = [], set()
    for l in f.get("links", []):
        if not_block(l["f"]) or not_block(l["t"]):
            continue
        a, b = canon_of(l["f"]), canon_of(l["t"])
        key = (a.lower(), b.lower(), (l.get("l") or "").lower())
        if a != b and key not in seen:
            seen.add(key)
            links.append({**l, "f": a, "t": b})
    f["blocks"], f["links"] = blocks, links


def tldr_fallback(doc: SpecDoc) -> str:
    """No model: first two sentences of the introduction/overview."""
    target = next((s.idx for s in doc.sections if re.search(r"intro|overview|purpose|summary|scope", s.title, re.I)), None)
    for l in doc.lines:
        if l.kind == "p" and len(l.text) > 60 and (target is None or l.sec == target):
            sents = re.split(r"(?<=[.!?])\s+", l.text)
            return " ".join(sents[:2])
    return ""
