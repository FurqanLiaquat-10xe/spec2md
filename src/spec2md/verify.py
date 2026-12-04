"""Final check: after all facts and findings exist and before the guide is written, tally them with the spec text.

Zero-token (always):
  names      the names in each fact appear in the lines it cites (or, if not, anywhere in the spec)
  numbers    a cycle count in a dependency appears in its cited text
  priority   a pair taken from a "decreasing/increasing priority" list keeps the list's order
  registers  no two fields overlap and msb >= lsb
  quotes     text a finding quotes from the spec is really in the spec
  missing    "no rule for EVENT in STATE was found": if one spec sentence names both, the finding is
             probably an extraction miss; it is downgraded to low and says where the spec mentions it
One optional model pass (cited lines + claims, batched; 0 calls without a model):
  supported  each model-extracted claim (dependency, transition, priority, error) is ok / wrong / unclear
Facts found wrong get "chk" set, so the quiz never asks about them; every problem is listed in the guide.
"""
from __future__ import annotations

import re

from .analysis import sentences
from .insights import short_name
from .ir import SpecDoc
from .llm import Provider, est_tokens, parse_json

STOP = set("the a an of to into from in on by and or is are be been when with for any other same as then that this "
           "it its at if not no all each set sets clear clears value bit bits field register".split())
SYSTEM = ("You check facts extracted from a specification against the specification's own text. Judge each claim only "
          "from the numbered spec lines given. ok = the lines state it; wrong = the lines say something different; "
          "unclear = the lines do not settle it. Reply with one minified JSON object only.")


def _norm(t: str) -> str:
    return re.sub(r"\s+", " ", (t or "").replace("­", "").replace("- ", "-")).lower()


def _words(name: str) -> list[str]:
    """The identifying words of a name: 'trap into HS-mode' -> ['trap', 'hs-mode']; 'hstatus.VTSR=1' -> ['hstatus', 'vtsr']."""
    ws = re.findall(r"[A-Za-z][\w-]*", re.sub(r"\([^)]*\)", " ", short_name(name or "")).replace(".", " ").replace("/", " "))
    return [w.lower() for w in ws if w.lower() not in STOP and (len(w) > 2 or not w.islower())]


def _found(words: list[str], text: str) -> float:
    """Share of the words in text; long words match by stem ('hs-qualification' ~ 'hs-qualified')."""
    def stem(w):
        return re.escape(w) + r"(?![\w-])" if len(w) < 7 else re.escape(w[:-(len(w) * 2 // 5)])
    return sum(bool(re.search(rf"(?<![\w-]){stem(w)}", text)) for w in words) / len(words) if words else 1.0


def claims(facts: dict) -> list[dict]:
    """Every checkable fact as {kind, text, names, s, ref}; ref is the fact itself (marked with "chk" if wrong)."""
    out = []
    for x in facts.get("relations", []):
        if x.get("src") == "model" or x.get("conf") == "high":
            out.append({"kind": "dependency", "ref": x, "s": x.get("s", []), "names": [x["a"], x["b"]],
                        "text": f"{x['a']} {x['r']} {x['b']}" + (f" when {x['when']}" if x.get("when") else "")
                                + (f", {x['cyc']} cycle(s) later" if x.get("cyc") else "")})
    for m in facts.get("fsm", []):
        for t in m.get("tr", []):
            out.append({"kind": "transition", "ref": t, "s": t.get("s", []) or m.get("s", []), "names": [t["f"], t["t"]],
                        "text": f"{m.get('name') or 'FSM'}: from {t['f']}, {t.get('c') or 'unconditionally'}, it goes to {t['t']}"})
    for p in facts.get("model_prio", []):
        if p.get("hi") and p.get("lo"):
            out.append({"kind": "priority", "ref": p, "s": p.get("s", []), "names": [p["hi"], p["lo"]],
                        "text": f"{p['hi']} has priority over {p['lo']}" + (f" ({p['t']})" if p.get("t") else "")})
    for e in facts.get("errors", []):
        if e.get("detect") or e.get("report"):
            out.append({"kind": "error", "ref": e, "s": e.get("s", []), "names": [e.get("report") or e["n"]],
                        "text": f"error '{e['n']}': detected when {e.get('detect') or 'not stated'}; "
                                f"reported by {e.get('report') or 'not stated'}"})
    return out


def run(doc: SpecDoc, facts: dict, provider: Provider | None = None, log=print) -> dict:
    lines = {l.id: l for l in doc.lines}
    full = _norm(" ".join(l.text for l in doc.lines))
    probs: list[dict] = []

    def bad(sev, kind, what, issue, s, ref=None, mark=""):
        probs.append({"sev": sev, "kind": kind, "what": what, "issue": issue, "s": list(s or [])[:3]})
        if ref is not None and mark:
            ref["chk"] = mark

    def window(s):  # the cited lines and their neighbours: a sentence often wraps onto the next line
        return _norm(" ".join(lines[j].text for i in s or [] for j in (i - 1, i, i + 1) if j in lines))

    cl = claims(facts)
    for c in cl:
        near = window(c["s"])
        for name in c["names"]:
            ws = _words(name)
            if _found(ws, near) >= 0.6:
                continue
            if _found(ws, full) >= 0.6:
                bad("low", c["kind"], c["text"], f"`{name}` is not in the cited lines (it is elsewhere in the spec): "
                                                 "the citation may point to the wrong place.", c["s"])
            else:
                bad("medium", c["kind"], c["text"], f"the spec never uses the words of `{name}`; check this fact.",
                    c["s"], c["ref"], "unsupported")
        x = c["ref"]
        if c["kind"] == "dependency" and str(x.get("cyc", "")).strip().isdigit() and not re.search(rf"\b{x['cyc']}\b", near):
            bad("medium", "dependency", c["text"], f"the cited text does not mention {x['cyc']} cycle(s).", c["s"], x, "unsupported")
        if c["kind"] == "priority":
            hi, lo = _norm(x["hi"]), _norm(x["lo"])
            for sent in sentences(" ".join(lines[i].text for i in x.get("s", []) if i in lines)):
                n = _norm(sent)
                at = [re.search(rf"(?<![\w-]){re.escape(w)}(?![\w-])", n) for w in (hi, lo)]
                if all(at) and re.search(r"(de|in)creasing priority", n):
                    first = at[0].start() < at[1].start()
                    if first != ("decreasing" in n):
                        bad("high", "priority", c["text"], f"the spec lists them the other way round: “{sent[:160]}”",
                            x["s"], x, "wrong")
    for r in facts.get("registers", []):
        fs = [f for f in r.get("fields", []) if isinstance(f.get("msb"), int) and isinstance(f.get("lsb"), int)]
        for f in fs:
            if f["msb"] < f["lsb"]:
                bad("medium", "register", f"{r['n']}.{f['n']}", f"msb {f['msb']} is below lsb {f['lsb']}.", r.get("s"))
        for i, a in enumerate(fs):
            for b in fs[i + 1:]:
                if a["lsb"] <= b["msb"] and b["lsb"] <= a["msb"]:
                    bad("medium", "register", f"{r['n']}: {a['n']} [{a['msb']}:{a['lsb']}] and {b['n']} [{b['msb']}:{b['lsb']}]",
                        "these fields overlap; one of the bit positions is wrong.", r.get("s"))
    for g in facts.get("gaps", []) + facts.get("issues", []):
        t = g.get("t", "")
        for q in re.findall(r"“([^”]{12,})”", t):
            q = _norm(q.rstrip("…").rstrip("."))[:120]
            if q and q not in full:
                bad("medium", "finding", t[:120], "the quoted text is not in the spec word for word.", g.get("s"))
        m = re.search(r"no rule for `([^`]+)` in (.+?) was found", t)
        if m:
            ev, states = m.group(1), re.findall(r"`([^`]+)`", m.group(2))
            seen = {}
            for l in doc.lines:
                for sent in sentences(l.text):
                    n = _norm(sent)
                    if _norm(ev) in n:
                        for st in states:
                            if st not in seen and re.search(rf"(?<![\w-]){re.escape(_norm(st))}(?![\w-])", n):
                                seen[st] = (l, sent)
            if seen:
                where = "; ".join(f"`{st}` on p.{l.page} (“{sent[:110]}”)" for st, (l, sent) in seen.items())
                g["t"] = t + f" Final check: the spec mentions `{ev}` together with {where}; this is probably an extraction miss."
                if len(seen) == len(states):
                    g["sev"] = "low"
                bad("low", "finding", t[:120], f"the spec does mention `{ev}` with {', '.join(seen)}: "
                                               "the state machine probably missed those transitions.", [l.id for l, _ in seen.values()])

    stats = {"claims": len(cl), "model": False, "ok": 0, "wrong": 0, "unclear": []}
    if provider is not None and provider.enabled and cl:
        _model(cl, lines, provider, stats, bad, log)
    facts["final_check"] = {**stats, "problems": probs}
    log(f"      final check: {len(cl)} claims, {sum(p['sev'] != 'low' for p in probs)} problems, {sum(p['sev'] == 'low' for p in probs)} notes"
        + (f"; model: {stats['ok']} ok, {stats['wrong']} wrong, {len(stats['unclear'])} unclear" if stats["model"] else ""))
    return facts["final_check"]


def _model(cl, lines, provider, stats, bad, log, budget=3500):
    """Batches of claims with the lines they cite (each line sent once per batch)."""
    batches, cur, ids, tok = [], [], set(), 0
    for c in sorted(cl, key=lambda c: min(c["s"] or [0])):
        need = {j for i in c["s"][:4] for j in (i - 1, i, i + 1) if j in lines} - ids
        t = sum(est_tokens(lines[j].text[:700]) for j in need) + est_tokens(c["text"])
        if cur and (tok + t > budget or len(cur) >= 40):
            batches.append((cur, ids))
            cur, ids, tok = [], set(), 0
            need = {j for i in c["s"][:4] for j in (i - 1, i, i + 1) if j in lines}
        cur.append(c)
        ids |= need
        tok += t
    if cur:
        batches.append((cur, ids))
    for cs, ids in batches:
        spec = "\n".join(f"L{j} p.{lines[j].page}: {lines[j].text[:700]}" for j in sorted(ids))
        cmap = {f"C{k + 1}": c for k, c in enumerate(cs)}
        user = ('Return {"r":[{"c":"C1","v":"ok|wrong|unclear","why":"for wrong or unclear: what the spec lines say, quoted"}]}\n'
                f"SPEC LINES:\n{spec}\nCLAIMS:\n" + "\n".join(f"{k} (cites {', '.join(f'L{i}' for i in c['s'][:4])}): {c['text']}"
                                                            for k, c in cmap.items()))
        try:
            data = parse_json(provider.ask(SYSTEM, user, 2500, tag="final-check"))
        except Exception as e:  # noqa: BLE001 - the check is a bonus; never lose the guide over it
            log(f"    ! final check (model) skipped: {e}")
            return
        stats["model"] = stats["model"] or bool(data.get("r"))
        for r in data.get("r") or []:
            c = cmap.get(str(r.get("c", "")).strip()) if isinstance(r, dict) else None
            if c is None:
                continue
            v = str(r.get("v", "")).lower()
            if v == "ok":
                stats["ok"] += 1
            elif v == "wrong":
                stats["wrong"] += 1
                bad("high", c["kind"], c["text"], "the spec says otherwise: " + str(r.get("why") or "")[:240], c["s"], c["ref"], "wrong")
            elif v == "unclear":
                stats["unclear"].append({"kind": c["kind"], "what": c["text"], "why": str(r.get("why") or "")[:200], "s": c["s"][:3]})
