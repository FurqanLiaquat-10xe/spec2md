"""Stage 6: write SPEC_GUIDE.md, diagrams (SVG), animations (GIF), testplan.csv, assertions.sv."""
from __future__ import annotations

import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import quote

import csv
import io

from . import animate as anim
from . import insights as INS
from .analysis import enrich
from . import diagrams as D
from . import ingest
from .ir import SpecDoc
from .render import arch_mermaid, fsm_mermaid, mid, normalise_wave

TOPICS = [("reset", "Reset"), ("backpressure", "Backpressure / stalls"), ("error", "Errors and recovery"),
          ("cdc", "Clock-domain crossings")]
SECTIONS = ["5-Minute TL;DR", "Glossary", "Design Intent", "External Interface", "Architecture & Data Flow",
            "Operation Walkthrough", "State Machines", "Timing & Protocols", "Dependencies & Interactions",
            "Errors & Priorities", "Unhappy Paths", "Signal Reference", "Register Map", "Requirements",
            "Hidden Information & Open Questions", "Verification Scenarios", "Learning Path", "Self-Check Quiz",
            "Coverage & Traceability", "Final Check Against the Spec"]
SEV_ORDER = {"high": 0, "medium": 1, "low": 2}


def anchor(i: int, title: str) -> str:
    return f"#{i}-" + re.sub(r"[^a-z0-9 -]", "", title.lower()).replace(" ", "-")


def ref(title: str) -> str:
    i = SECTIONS.index(title) + 1
    return f"[section {i}]({anchor(i, title)})"


class Writer:
    def __init__(self, doc: SpecDoc, out: Path, spec: Path):
        self.doc, self.out, self.md = doc, out, []
        try:
            rel = os.path.relpath(spec.resolve(), out.resolve()).replace(os.sep, "/")
            self.spec_rel = quote(rel, safe="/.-_~")  # spaces and non-ASCII names must not break links
        except ValueError:  # Windows: spec and output on different drives
            self.spec_rel = spec.resolve().as_uri()
        self.used_pages: set[int] = set()

    def cite(self, ids, plain: bool = False) -> str:
        seen, parts = set(), []
        for i in ids or []:
            ln = self.doc.line(int(i)) if str(i).lstrip("-").isdigit() else None
            if ln is None:
                continue
            sec = self.doc.sections[ln.sec].label
            key = (ln.page, sec)
            if key in seen:
                continue
            seen.add(key)
            self.used_pages.add(ln.page)
            label = f"p.{ln.page} {sec}" if ln.page else sec
            parts.append(label if plain else (f"[{label}]({self.spec_rel}#page={ln.page})" if ln.page else f"[{sec}]"))
            if len(parts) == 2:
                break
        return (", " if plain else " ").join(parts)

    def pages(self, ids) -> str:
        ps = sorted({self.doc.lines[i].page for i in ids if 0 <= i < len(self.doc.lines) and self.doc.lines[i].page})
        return ", ".join(f"p.{p}" for p in ps[:6]) + (" …" if len(ps) > 6 else "")

    def w(self, *lines: str) -> None:
        self.md.extend(lines)

    def svg(self, name: str, scene, alt: str) -> None:
        p = self.out / "assets" / "diagrams" / f"{name}.svg"
        p.write_text(scene.to_svg(), encoding="utf-8")
        self.w(f"![{esc(alt)}]({p.relative_to(self.out).as_posix()})", "")


def esc(s) -> str:
    # "*" would start emphasis ("req_* and rsp_* signals" turns italic)
    return re.sub(r"\s+", " ", str(s or "")).replace("|", "\\|").replace("*", "&#42;").strip()


def _fig_kind(cap: str) -> str:
    return "fsm" if re.search(r"state|fsm", cap, re.I) else "timing" if re.search(r"timing|waveform|handshake", cap, re.I) else "arch"


def _bits(f: dict) -> str:
    return "?" if f["msb"] is None else f"[{f['msb']}]" if f["msb"] == f["lsb"] else f"[{f['msb']}:{f['lsb']}]"


def head(W: Writer, title: str) -> None:
    W.w(f"## {SECTIONS.index(title) + 1}. {title}", "")


def _ports(facts: dict, sigs: list[dict]) -> dict[str, list[dict]]:
    by = {s["n"].lower(): s for s in sigs}
    ports: dict[str, list[dict]] = defaultdict(list)
    for p in facts.get("ports", []):
        for g in p.get("sig", []):
            s = by.get(g.lower())
            if s and s not in ports[p["b"].lower()]:
                ports[p["b"].lower()].append(s)
    if not ports:  # fallback: signals mentioned in the same sentence as a block
        idx = facts.get("index", {})
        for b in facts.get("blocks", []):
            lines = set(idx.get(b["n"], []))
            for s in sigs:
                if lines & set(idx.get(s["n"], [])):
                    ports[b["n"].lower()].append(s)
    return ports


def build(doc: SpecDoc, facts: dict, out: Path, spec: Path, meta: dict, do_animate: bool) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    (out / "assets" / "diagrams").mkdir(parents=True, exist_ok=True)
    W = Writer(doc, out, spec)
    model_ran = meta.get("provider", "none") != "none"
    sigs, regs, fsms, tims = facts.get("signals", []), facts.get("registers", []), facts.get("fsm", []), facts.get("timing", [])
    colors = D.group_colors(sigs)
    groups: dict[str, list] = {}
    for s in sigs:
        groups.setdefault(s.get("g") or "Other", []).append(s)
    gaps = _all_gaps(facts)
    enrich(gaps)
    grouped: dict[str, list] = {}
    for g in gaps:
        grouped.setdefault(g["cat"], []).append(g)
    cats = dict(sorted(grouped.items(), key=lambda kv: (-sum(g["sev"] == "high" for g in kv[1]),
                                                        -sum(g["sev"] == "medium" for g in kv[1]), kv[0])))
    answers = _load_answers([out / "hidden_info.csv"] + ([Path(meta["answers"])] if meta.get("answers") else []))
    n = 0
    for c, gs in cats.items():
        gs.sort(key=lambda g: (bool(answers.get(INS.gap_key(g), {}).get("answer")), SEV_ORDER.get(g["sev"], 3)))
        for g in gs:
            n += 1
            g["id"], g["key"] = f"H-{n:02d}", INS.gap_key(g)
            if g["key"] in answers:
                g.update(answers[g["key"]])
    graph = INS.build_graph(facts)
    walk = INS.walkthrough(facts, graph, gaps)
    scen = INS.scenarios(facts, graph, gaps)
    quiz = INS.mcqs(facts)
    fc = facts.get("final_check") or {}
    imp = INS.impact(facts, graph)
    rels_by = defaultdict(list)
    for x in facts.get("relations", []):
        rels_by[x["a"]].append(f"→ {x['b']} ({x['r']})")
        rels_by[x["b"]].append(f"← {x['a']} ({x['r']})")

    figs: dict[str, list] = defaultdict(list)
    cap_pages = {l.page for l in doc.lines if ingest.FIG_CAPTION.match(l.text)}
    if spec.suffix.lower() == ".pdf" and cap_pages:
        try:
            for fg in ingest.pdf_figures(spec, out / "assets" / "figures", cap_pages):
                figs[_fig_kind(fg["cap"])].append(fg)
        except Exception as e:  # noqa: BLE001 - a figure is a bonus; never lose the guide over it
            print(f"[spec2md] Could not extract figures: {e}", file=sys.stderr)

    def show_figs(kind: str) -> None:
        for fg in figs.get(kind, []):
            W.used_pages.add(fg["page"])
            W.w(f"![Figure {fg['n']}: {esc(fg['cap'])}]({fg['file'].relative_to(out).as_posix()})", "",
                f"_Figure {fg['n']}: {esc(fg['cap'])}. Picture copied from the spec, [p.{fg['page']}]({W.spec_rel}#page={fg['page']})._", "")

    u = meta.get("usage", {})
    W.w(f"# {doc.title} — Developer Guide", "",
        f"> Generated by Spec2MD {meta.get('version', '')} from `{spec.name}` ({doc.pages or '?'} pages, parser: {doc.parser}). "
        + (f"Scope: section(s) {meta['scope']} only. " if meta.get("scope") else "") +
        f"Model: {meta.get('model') or 'none (deterministic only)'}; tokens in/out: {u.get('tokens_in', 0)}/{u.get('tokens_out', 0)}"
        f"{' (estimated)' if u.get('estimated') else ''}, calls: {u.get('calls', 0)}, cache hits: {u.get('cache_hits', 0)}.",
        "> Every fact links to the spec page it came from. This guide is a map: check the cited page before you code or test against a detail.",
        "")
    pending = facts.get("pending", [])
    if pending:
        W.w(f"> **Incomplete:** {len(pending)} part(s) of the spec were not analysed because the model's quota ran out. "
            "Run the same command again later: finished parts are cached and cost nothing, only the rest is sent.", "")
    W.w("**Contents:** " + " · ".join(f"[{t}]({anchor(i + 1, t)})" for i, t in enumerate(SECTIONS)), "")

    # 1 TL;DR ---------------------------------------------------------------
    head(W, "5-Minute TL;DR")
    W.w(facts.get("tldr") or "_No summary found in the introduction._", "")
    pts = []
    if sigs:
        pts.append(f"{sum(1 for s in sigs if s.get('dir') == 'IN')} inputs and {sum(1 for s in sigs if s.get('dir') != 'IN')} outputs in {len(groups)} groups ({ref('External Interface')})")
    if facts.get("blocks"):
        pts.append(f"{len(facts['blocks'])} main blocks ({ref('Architecture & Data Flow')})")
    if fsms:
        pts.append(f"{len(fsms)} state machine(s) ({ref('State Machines')})")
    if regs:
        pts.append(f"{len(regs)} registers ({ref('Register Map')})")
    sev = Counter(g["sev"] for g in gaps if not g.get("answer"))
    if gaps:
        n_ans = sum(1 for g in gaps if g.get("answer"))
        pts.append(f"**{sev.get('high', 0)} high-priority open questions** and {sev.get('medium', 0)} medium ({ref('Hidden Information & Open Questions')})"
                   + (f"; {n_ans} answered" if n_ans else ""))
    if scen:
        pts.append(f"{len(scen)} verification scenarios the spec implies but does not list ({ref('Verification Scenarios')})")
    if quiz:
        pts.append(f"{len(quiz)} multiple-choice questions to test your understanding ({ref('Self-Check Quiz')})")
    if fc:
        pts.append(f"Final check against the spec: {fc.get('claims', 0)} facts checked, "
                   f"{sum(p['sev'] != 'low' for p in fc.get('problems', []))} problems found "
                   f"({ref('Final Check Against the Spec')})")
    if pts:
        W.w(*[f"- {p}" for p in pts], "")

    # 2 Glossary ------------------------------------------------------------
    head(W, "Glossary")
    gl = sorted(facts.get("glossary", []), key=lambda g: g["term"].lower())
    if gl:
        big = len(gl) > 12
        if big:
            W.w(f"<details><summary>{len(gl)} terms</summary>", "")
        W.w("| Term | Meaning | Source |", "|---|---|---|", *[f"| **{esc(g['term'])}** | {esc(g['meaning'])} | {W.cite(g['s'])} |" for g in gl])
        W.w(*(["", "</details>"] if big else []), "")
    und = facts.get("undefined_acronyms", [])
    if und:
        W.w("Used often but never defined: " + ", ".join(f"`{a['term']}` ({a['uses']}×)" for a in und[:15]) + ". Ask what they mean.", "")
    if not gl and not und:
        W.w("_No terms found._", "")

    # 3 Intent --------------------------------------------------------------
    head(W, "Design Intent")
    any_intent = False
    for key, title in (("purpose", "Why it exists"), ("uses", "Key use cases"), ("constraints", "Constraints")):
        its = facts.get(key, [])
        if its:
            any_intent = True
            W.w(f"**{title}**", "", *[f"- {esc(i['t'])} {W.cite(i['s'])}" for i in its], "")
    if not any_intent:
        W.w("_" + ("The spec does not state its purpose clearly." if model_ran else "Run with a model (--provider) to extract design intent.") + "_", "")

    # 4 Interface -----------------------------------------------------------
    head(W, "External Interface")
    if sigs:
        W.w("Every port of the design, grouped by interface. Inputs on the left, outputs on the right; "
            "a slash with a number marks a bus and its width, a triangle marks a clock, a circle an active-low signal.", "")
        W.svg("interface", D.interface_symbol(sigs, doc.title or "Design"), "Interface block symbol")
        W.w("| Interface | Inputs | Outputs | Bidirectional |", "|---|---|---|---|")
        for g, ss in groups.items():
            c = lambda d: sum(1 for s in ss if s.get("dir") == d)  # noqa: E731
            W.w(f"| {esc(g)} | {c('IN')} | {c('OUT')} | {c('INOUT')} |")
        W.w("")
    else:
        W.w("_No signal table found._", "")

    # 5 Architecture --------------------------------------------------------
    head(W, "Architecture & Data Flow")
    show_figs("arch")
    blocks, links = facts.get("blocks", []), facts.get("links", [])
    ports = _ports(facts, sigs)
    if blocks:
        W.svg("architecture", D.architecture(blocks, links, ports, doc.title or "Design", colors=colors), "Architecture")
        if do_animate and links:
            g = anim.flow_gif(blocks, links, ports, doc.title or "Design", facts.get("flow"), out / "assets" / "animations" / "transaction-flow.gif", colors)
            if g:
                W.w("**Transaction flow** (animated):", "", f"![Main transaction moving through the blocks]({g.relative_to(out).as_posix()})", "")
        W.w("| Block | Role | Interface signals | Source |", "|---|---|---|---|",
            *[f"| **{esc(b['n'])}** | {esc(b.get('d'))} | {', '.join('`' + s['n'] + '`' for s in ports.get(b['n'].lower(), [])[:8]) or '-'} | {W.cite(b['s'])} |" for b in blocks], "")
        W.w("<details><summary>Mermaid source (editable)</summary>", "", "```mermaid", arch_mermaid(blocks, links), "```", "", "</details>", "")
    else:
        W.w("_" + ("No blocks described in the text." if model_ran else "Run with a model to extract the architecture.") + "_", "")
    if facts.get("clocks"):
        W.w("**Clocks:** " + "; ".join(f"`{esc(c.get('n') or c.get('t'))}` {esc(c.get('d'))} {W.cite(c['s'])}" for c in facts["clocks"]), "")

    # 6 Operation walkthrough --------------------------------------------
    head(W, "Operation Walkthrough")
    main = max(fsms, key=lambda f: len(f["states"])) if fsms else None
    if main and walk:
        W.w(f"The main operation through **{esc(main.get('name') or 'the main FSM')}**, step by step: what moves it on, "
            "which signals and register fields matter at that step, what it drives, and which open questions touch it.", "",
            "| Step | State | Moves on when | Signals involved | Registers that matter | Drives | Other exits | Open questions | Source |",
            "|---|---|---|---|---|---|---|---|---|",
            *[f"| {w['n']} | `{w['state']}` | " + (f"→ `{w['next']}` when {esc(w['cond']) or '?'}" if w["next"] else "end") + " | "
              f"{', '.join('`' + x + '`' for x in w['signals']) or '-'} | {', '.join('`' + x + '`' for x in w['regs']) or '-'} | "
              f"{', '.join('`' + x + '`' for x in w['drives']) or '-'} | {esc('; '.join(w['other_exits'])) or '-'} | "
              f"{', '.join(_hlink(q) for q in w['questions'][:5]) or '-'} | {W.cite(w['s'])} |" for w in walk], "")
    elif main:
        W.w(f"The most common sequence through **{esc(main.get('name') or 'the main FSM')}** is not stated; see {ref('State Machines')}.", "")
    if main and do_animate:
        g = anim.fsm_gif(D.path_only(main), out / "assets" / "animations" / f"fsm-{mid(main.get('name') or 'fsm')}.gif", W.cite(main["s"], plain=True))
        if g:
            W.w(f"![Main operation through {esc(main.get('name'))}]({g.relative_to(out).as_posix()})", "")
    if main and tims:
        W.w(f"The cycle-level view is in {ref('Timing & Protocols')}.", "")
    if not main:
        W.w(f"_No state machine found; follow the first timing diagram in {ref('Timing & Protocols')} instead._" if tims else "_Not enough information to trace the main operation._", "")

    # 7 FSMs ----------------------------------------------------------------
    head(W, "State Machines")
    show_figs("fsm")
    if not fsms:
        W.w("_" + ("No state machine described." if model_ran else "Run with a model to extract state machines.") + "_", "")
    for f in fsms:
        name = f.get("name") or "FSM"
        W.w(f"### {esc(name)}", "")
        parts = D.split_fsm(f)
        if len(parts) > 1:
            W.w(f"{len(f['tr'])} transitions, shown as {len(parts)} smaller figures, one per event:", "")
        for sub in parts:
            if len(parts) > 1:
                W.w(f"#### {esc(sub['name'].split(': ', 1)[-1])}", "")
            W.svg(f"fsm-{mid(sub['name'])}", D.fsm(sub, cite=W.cite(f["s"], plain=True)), f"{sub['name']} state diagram")
            W.w("| From | To | Condition | Source |", "|---|---|---|---|",
                *[f"| `{esc(t['f'])}` | `{esc(t['t'])}` | {esc(t.get('c'))} | {W.cite(t.get('s'))} |" for t in sub["tr"]], "")
        if len(parts) > 1:
            W.w("<details><summary>All transitions in one figure</summary>", "")
            W.svg(f"fsm-{mid(name)}", D.fsm(f, cite=W.cite(f["s"], plain=True)), f"{name} state diagram")
            W.w("</details>", "")
        W.w("<details><summary>States and Mermaid source</summary>", "", "| State | Meaning | Source |", "|---|---|---|",
            *[f"| `{esc(s['n'])}` | {esc(s.get('d'))} | {W.cite(s.get('s'))} |" for s in f["states"]],
            "", "```mermaid", fsm_mermaid(f), "```", "", "</details>", "")
        if do_animate and f is not main:
            g = anim.fsm_gif(D.path_only(f), out / "assets" / "animations" / f"fsm-{mid(name)}.gif", W.cite(f["s"], plain=True))
            if g:
                W.w(f"![{esc(name)} walkthrough]({g.relative_to(out).as_posix()})", "")

    # 8 Timing --------------------------------------------------------------
    head(W, "Timing & Protocols")
    show_figs("timing")
    if not tims:
        W.w("_" + ("No cycle-level timing described." if model_ran else "Run with a model to draw timing diagrams.") + "_", "")
    for i, t in enumerate(tims):
        wd = normalise_wave(t)
        if not wd["signal"]:
            continue
        name = t.get("name") or f"Timing {i + 1}"
        W.w(f"### {esc(name)}", "", f"{esc(t.get('d'))} {W.cite(t['s'])}", "")
        W.svg(f"timing-{i + 1}", D.timing(wd), name)
        if do_animate:
            g = anim.timing_gif(wd, out / "assets" / "animations" / f"timing-{i + 1}.gif")
            if g:
                W.w("<details><summary>Animated: cycle by cycle</summary>", "", f"![{esc(name)} cycle by cycle]({g.relative_to(out).as_posix()})", "", "</details>", "")
        W.w("<details><summary>What happens in each cycle</summary>", "", "| Cycle | Events |", "|---|---|",
            *[f"| {n.split(':')[0].replace('cycle ', '')} | {esc(n.split(':', 1)[1])} |" for n in D.timing_notes(wd)], "", "</details>", "")
        W.w("<details><summary>WaveDrom source</summary>", "", "```wavedrom", __import__("json").dumps(wd, indent=1), "```", "", "</details>", "",
            "_Drawn from the text, not copied from a spec figure: compare with the cited page._", "")

    # 9 Dependencies --------------------------------------------------------
    head(W, "Dependencies & Interactions")
    rels = facts.get("relations", [])
    kinds = facts.get("entity_kinds", {})
    # "Hypervisor status register (hstatus).VTSR" -> "hstatus.VTSR": long register names crowd figures and tables
    longs = sorted((k for k in kinds if INS.short_name(k) != k), key=len, reverse=True)

    def sh(text) -> str:
        text = str(text or "")
        for k in longs:
            text = text.replace(k, INS.short_name(k))
        return text

    def rows(xs):
        return ["| From | Relation | To | When | Cycles | Confidence | Source |", "|---|---|---|---|---|---|---|",
                *[f"| `{esc(sh(x['a']))}` | {esc(x['r'])} | `{esc(sh(x['b']))}` | {esc(x.get('when'))} | {esc(x.get('cyc'))} | "
                  f"{'stated' if x.get('conf') == 'high' else 'inferred'} | {W.cite(x.get('s'))} |" for x in xs], ""]
    if rels:
        nodes = [{"id": k, "label": sh(k), "kind": {"register": "control", "block": "other"}.get(v, v)} for k, v in kinds.items()]
        drawn = [x for x in rels if x["a"] in kinds and x["b"] in kinds]
        edges = [{"a": x["a"], "b": x["b"], "rel": x["r"], "cyc": x.get("cyc"), "conf": x.get("conf"), "x": x} for x in drawn]
        if edges:
            W.w("Which signals, register fields, states and errors affect each other. Solid arrows were stated in the spec "
                "and confirmed by the model; dashed arrows were inferred because two names appear in the same requirement.", "")
        dep_groups = D.split_graph(edges) if edges else []
        if len(dep_groups) > 1:
            W.w(f"{len(edges)} dependencies, shown as {len(dep_groups)} smaller figures: one per group of connected names, "
                "a busy name with everything around it, and the small leftovers together.", "")
        for i, (hub, es) in enumerate(dep_groups, 1):
            name = f"Around {sh(hub)}" if hub else "Other dependencies" if len(dep_groups) > 1 else "Dependencies"
            if len(dep_groups) > 1:
                W.w(f"#### {esc(name)}", "")
            W.svg("dependencies" if len(dep_groups) == 1 else f"dependencies-{i}", D.dependencies(nodes, es, name), f"{name} graph")
            W.w(*rows([e["x"] for e in es]))
        rest = [x for x in rels if x not in drawn]
        if rest:
            W.w("#### Not drawn" if dep_groups else "", *rows(rest))
    else:
        W.w("_No dependencies found between named signals, registers and states._", "")
    if imp["down"]:
        W.w("### What each register field and input eventually affects", "",
            "Followed through every stated relation and state transition, so indirect effects show up too. "
            "Each of these is something a change to that field or input can break.", "",
            "| Field / input | Affects | Longest chain | Source |", "|---|---|---|---|")
        for d in imp["down"][:40]:
            far = max(d["reach"].items(), key=lambda kv: len(kv[1]))
            W.w(f"| `{esc(sh(d['n']))}` | {', '.join('`' + sh(x) + '`' for x in list(d['reach'])[:10])}{' …' if len(d['reach']) > 10 else ''} | "
                f"{esc(sh(INS.path_text(d['n'], far[1])))} | {W.cite(far[1][0]['s'] if far[1] else [])} |")
        W.w("")
    if imp["up"]:
        W.w("### What can change each output and status field", "",
            "When one of these misbehaves, these are the places to look; when you check one, these are the stimuli to vary.", "",
            "| Output / status | Can be changed by | Source |", "|---|---|---|")
        for d in imp["up"][:40]:
            W.w(f"| `{esc(sh(d['n']))}` | {', '.join('`' + sh(x) + '`' for x in list(d['reach'])[:10])}{' …' if len(d['reach']) > 10 else ''} | "
                f"{W.cite(next(iter(d['reach'].values()))[0]['s'] if d['reach'] else [])} |")
        W.w("")

    # 10 Errors & priorities -----------------------------------------------
    head(W, "Errors & Priorities")
    errs = facts.get("errors", [])
    if errs:
        W.w("Every error condition and the four things a test needs to know about it. A dash means the spec does not say.", "",
            "| Error | Detected when | Reported via | Cleared by | Recovery | Source |", "|---|---|---|---|---|---|",
            *[f"| `{esc(e['n'])}` | {esc(e.get('detect') or '-')[:140]} | {esc(e.get('report') or '-')} | {esc(e.get('clear') or '-')[:120]} | "
              f"{esc(e.get('recover') or '-')[:120]} | {W.cite(e.get('s'))} |" for e in errs], "")
    else:
        W.w("_No error conditions found._", "")
    prio = facts.get("model_prio", [])
    W.w("**Priorities the spec states**", "")
    W.w(*([f"- {esc(p.get('t') or (str(p.get('hi')) + ' over ' + str(p.get('lo'))))} {W.cite(p['s'])}" for p in prio] or ["- None found."]), "")
    pg = [g for g in gaps if g["cat"] in ("priority", "simultaneity")]
    if pg:
        W.w("**Priorities and simultaneous events the spec does not settle**", "", *[f"- {esc(g['t'])} {W.cite(g['s'])}" for g in pg], "")

    # 11 Unhappy paths ------------------------------------------------------
    head(W, "Unhappy Paths")
    W.w("Most real bugs live here. What the spec says, and what it leaves open:", "")
    for key, title in TOPICS:
        said = [x for x in facts.get("unhappy", []) if x.get("topic") == key]
        open_ = [g for g in gaps if g["cat"] == key or (key == "backpressure" and g["cat"] == "protocol")]
        W.w(f"**{title}**", "")
        W.w(*[f"- {esc(x['t'])} {W.cite(x['s'])}" for x in said], *[f"- Open: {esc(x['t'])} {W.cite(x['s'])}" for x in open_[:6]])
        if not said and not open_:
            W.w("- " + ("Nothing found in the spec. Ask about it." if model_ran else "Not analysed (no model)."))
        W.w("")

    # 12 Signals ------------------------------------------------------------
    head(W, "Signal Reference")
    idx = facts.get("index", {})
    if not groups:
        W.w("_No signals found._", "")
    for g, ss in groups.items():
        W.w(f"<details><summary><b>{esc(g)}</b> ({len(ss)} signals)</summary>", "",
            "| Signal | Dir | Width | Clock | Reset | Description | Mentioned on | Related | Source |", "|---|---|---|---|---|---|---|---|---|",
            *[f"| `{esc(s['n'])}` | {esc(s.get('dir'))} | {esc(s.get('w'))} | {esc(s.get('clk'))} | {esc(s.get('rst'))} | {esc(s.get('d'))} | "
              f"{W.pages(idx.get(s['n'], []))} | {esc('; '.join(rels_by.get(s['n'], [])[:3]))} | {W.cite(s['s'])}{' (from text)' if s.get('o') == 'model' else ''} |" for s in ss],
            "", "</details>", "")

    # 13 Registers ----------------------------------------------------------
    head(W, "Register Map")
    if not regs:
        W.w("_No register map found._", "")
    else:
        # Summary tables often give only name + offset: drop columns that are empty for every register.
        code = lambda v: f"`{esc(v)}`" if str(v or "").strip() else ""  # noqa: E731
        cols = [("Register", lambda r: f"**{esc(r['n'])}**"), ("Offset", lambda r: code(r.get("off"))),
                ("Access", lambda r: esc(r.get("acc"))), ("Reset", lambda r: code(r.get("rst"))),
                ("Fields", lambda r: str(len(r["fields"])) if r.get("fields") else ""),
                ("Description", lambda r: esc(r.get("d"))), ("Source", lambda r: W.cite(r["s"]))]
        cols = [(h, fn) for h, fn in cols if h in ("Register", "Source") or any(fn(r) for r in regs)]
        W.w("| " + " | ".join(h for h, _ in cols) + " |", "|" + "---|" * len(cols),
            *["| " + " | ".join(fn(r) for _, fn in cols) + " |" for r in regs], "")
        for i, r in enumerate(regs):
            if not r.get("fields"):
                continue
            W.w(f"### {esc(r['n'])}", "")
            if any(x["msb"] is not None for x in r["fields"]):
                W.svg(f"reg-{mid(r['n'])}", D.register(r), f"{r['n']} bitfields")
            fl = sorted(r["fields"], key=lambda x: -(x["msb"] if x["msb"] is not None else -1))
            W.w("<details><summary>Fields</summary>", "", "| Bits | Field | Access | Reset | Description | Related | Source |", "|---|---|---|---|---|---|---|",
                *[f"| {_bits(x)} | `{esc(x['n'])}` | {esc(x.get('acc'))} | `{esc(x.get('rst'))}` | {esc(x.get('d'))} | "
                  f"{esc('; '.join(rels_by.get(r['n'] + '.' + x['n'], [])[:3]))} | {W.cite(x['s'])} |" for x in fl], "", "</details>", "")

    # 14 Requirements -------------------------------------------------------
    head(W, "Requirements")
    reqs = facts.get("requirements", [])
    if reqs:
        cnt = Counter(r["k"] for r in reqs)
        W.w(f"Every sentence that states an obligation or a behaviour: {cnt.get('MUST', 0)} MUST, {cnt.get('SHOULD', 0)} SHOULD, "
            f"{cnt.get('MAY', 0)} MAY, {cnt.get('BEHAVIOR', 0)} behaviour statements. These are what the test plan has to cover.", "")
        big = len(reqs) > 15
        if big:
            W.w(f"<details><summary>{len(reqs)} statements</summary>", "")
        W.w("| ID | Kind | Statement | Touches | Source |", "|---|---|---|---|---|",
            *[f"| {r['id']} | {r['k']} | {esc(r['t'])} | {', '.join('`' + e + '`' for e in r['ents'][:5])} | {W.cite(r['s'])} |" for r in reqs])
        W.w(*(["", "</details>"] if big else []), "")
    else:
        W.w("_No normative statements found._", "")

    # 15 Hidden information --------------------------------------------------
    head(W, "Hidden Information & Open Questions")
    if gaps:
        W.w("What the spec leaves unstated, leaves open or contradicts: the information you need before writing the test plan "
            "and the verification scenarios. Each finding says why it matters for verification, the question to ask the spec "
            "owner, and the scenarios it points to. All of it is also in [`hidden_info.csv`](hidden_info.csv) "
            "(opens in Excel or Google Sheets).", "")
        if any(g.get("answer") for g in gaps):
            W.w("Answers recorded in `hidden_info.csv` are shown with each finding; answered findings are listed last in their category.", "")
        top = INS.must_know(gaps)
        if top:
            W.w("### Read these first", "",
                "The findings most likely to change the test plan or hide a feature to test: undecided behaviour, "
                "contradictions, priorities, missing rules, error handling and reset.", "",
                *[f"{i}. [{g['id']}](#{g['id'].lower()}) ({g['sev']}, {g['cat']}): {esc(g['t'])}" for i, g in enumerate(top, 1)], "")
        W.w("| Category | High | Medium | Low |", "|---|---|---|---|",
            *[f"| [{c}](#{_slug('hidden-' + c)}) | {sum(g['sev'] == 'high' for g in gs)} | {sum(g['sev'] == 'medium' for g in gs)} | "
              f"{sum(g['sev'] == 'low' for g in gs)} |" for c, gs in cats.items()], "")
        for c, gs in cats.items():
            W.w(f'<a id="{_slug("hidden-" + c)}"></a>', "", f"### {c.capitalize()}", "", f"_Why it matters: {gs[0]['why']}_", "",
                "| # | Severity | Finding | Question to ask | Scenarios to consider | Source |", "|---|---|---|---|---|---|")
            for g in gs:
                by = "" if g.get("by", "check") == "check" else f" _(found by {g['by']})_"
                ans = f"<br>**Answer ({esc(g.get('status') or 'answered')}):** {esc(g['answer'])}" if g.get("answer") else ""
                W.w(f'| <a id="{g["id"].lower()}"></a>{g["id"]} | {g["sev"]} | {esc(g["t"])}{by}{ans} | {esc(g.get("q"))} | {esc(g["scen"])} | {W.cite(g["s"])} |')
            W.w("")
        (out / "hidden_info.csv").write_text(_gaps_csv([g for gs in cats.values() for g in gs], lambda ids: W.cite(ids, plain=True)), encoding="utf-8")
    else:
        W.w("_None found._", "")

    # 16 Verification scenarios --------------------------------------------
    head(W, "Verification Scenarios")
    if scen:
        (out / "scenarios.csv").write_text(_scen_csv(scen, lambda ids: W.cite(ids, plain=True)), encoding="utf-8")
        kinds_ = Counter(x["kind"] for x in scen)
        W.w("Scenarios the spec implies but never lists, worked out from the dependencies, state machines, errors and "
            "registers above. They are not a test plan: they are the situations a test plan has to decide about. "
            "Each one links to the open questions that decide its expected result. Also in [`scenarios.csv`](scenarios.csv).", "",
            "| Kind | Scenarios |", "|---|---|", *[f"| {k} | {v} |" for k, v in kinds_.items()], "")
        for k in kinds_:
            W.w(f"### {k}", "", "| # | Scenario | Why it is hidden in the spec | Open questions | Source |", "|---|---|---|---|---|",
                *[f"| {x['id']} | {esc(x['t'])} | {esc(x['why'])} | {', '.join(_hlink(h) for h in x['h']) or '-'} | {W.cite(x['s'])} |"
                  for x in scen if x["kind"] == k], "")
    else:
        W.w("_Not enough facts to derive scenarios._", "")

    # 17 Learning path ------------------------------------------------------
    head(W, "Learning Path")
    W.w("Read the spec outside-in instead of front to back.", "")

    def secs_matching(rx):
        hits = [s for s in doc.sections if s.idx and re.search(rx, s.title, re.I)]
        return ", ".join((f"[{s.label} {esc(s.title)}]({W.spec_rel}#page={s.page})" if s.page else f"{s.label} {esc(s.title)}") for s in hits[:6]) or "-"
    W.w(f"1. **Boundary (30-60 min):** the TL;DR, {ref('Design Intent')} and {ref('External Interface')}; in the spec: {secs_matching(r'intro|overview|purpose|feature|interface|port|signal')}.",
        f"2. **Main operation (about 2 h):** {ref('Operation Walkthrough')} first, then {ref('Architecture & Data Flow')} to {ref('Timing & Protocols')}; in the spec: {secs_matching(r'operation|state|fsm|protocol|timing|transfer|flow|transaction')}.",
        f"3. **Interactions:** {ref('Dependencies & Interactions')} (what each field and input eventually affects) and {ref('Errors & Priorities')}.",
        f"4. **Unhappy paths:** {ref('Unhappy Paths')}; answer the reset, backpressure, error and CDC questions in writing.",
        "5. **Redraw from memory:** close everything, draw the block diagram and the main FSM, then compare.",
        f"6. **Questions doc:** send `hidden_info.csv` ({ref('Hidden Information & Open Questions')}) to the spec owner; type the replies into its Answer column and re-run: they appear in the guide.",
        f"7. **Scenarios:** go through {ref('Verification Scenarios')} (`scenarios.csv`) and decide for each one what your test plan expects; the linked questions tell you what must be answered first.",
        f"8. **Reference only:** registers and detailed tables; in the spec: {secs_matching(r'register|csr|memory map|address')}.", "")

    # 18 Self-check ---------------------------------------------------------
    head(W, "Self-Check Quiz")
    if quiz:
        (out / "quiz.csv").write_text(_quiz_csv(quiz, lambda ids: W.cite(ids, plain=True)), encoding="utf-8")
        W.w("Multiple-choice questions on situations from the spec. Every right answer is a cited fact that passed the "
            f"final check ({ref('Final Check Against the Spec')}); the wrong options are other facts of the same kind. "
            "Also in [`quiz.csv`](quiz.csv) for a quiz tool.", "")
        if quiz:  # a few cards, one per kind with a walked scenario first: static images, GIFs with --animate-quiz
            gif = bool(meta.get("animate_quiz"))
            byname = {m.get("name"): m for m in fsms}
            cards = [next((x for x in quiz if x["kind"] == k), None) for k in ("Scenario", "Priority", "Register", "Cause and effect")]
            shown = []
            for x in [c for c in cards if c]:
                g = anim.quiz_card(x, out / "assets" / ("animations" if gif else "diagrams") / f"quiz-{x['id']}.{'gif' if gif else 'png'}",
                                   W.cite(x["s"], plain=True), byname.get((x.get("walk") or {}).get("fsm")), gif)
                if g:
                    shown.append(f'<img src="{g.relative_to(out).as_posix()}" alt="Quiz card {x["id"]}: {esc(x["kind"])}" width="100%">')
            W.w(*[line for img in shown for line in (img, "")])
        for x in quiz:
            W.w(f"**{x['id']}** ({x['kind']}) {x['q']}", "", *[f"- {'ABCD'[i]}. {esc(o)}" for i, o in enumerate(x["opts"])], "",
                f"<details><summary>Answer</summary>{'ABCD'[x['ans']]}. {esc(x['why'])} {W.cite(x['s'])}</details>", "")
    else:
        W.w("_Not enough facts to generate questions._", "")

    # 19 Coverage -----------------------------------------------------------
    head(W, "Coverage & Traceability")
    pl = meta.get("plan")
    kc = Counter(facts.get("table_kinds", {}).values())
    n_pending_secs = sum(len(p) for p in pending)
    rows = [("Pages", f"{doc.pages or 'n/a'} total; {len([p for p in W.used_pages if p])} cited in this guide"),
            ("Tables", ", ".join(f"{v} {k}" for k, v in sorted(kc.items())) or "none"),
            ("Sections sent to the model", f"{(sum(len(c.secs) for c in pl.chunks) - n_pending_secs) if pl and model_ran else 0} of {len(doc.sections) - 1}"
             + (f" ({n_pending_secs} pending: quota)" if n_pending_secs else "")),
            ("Model facts dropped (bad or missing citations)", str(facts.get("dropped", 0))),
            ("Requirements / dependencies / open questions", f"{len(reqs)} / {len(rels)} / {len(gaps)}"),
            ("Tokens in / out", f"{u.get('tokens_in', 0)} / {u.get('tokens_out', 0)}{' (estimated)' if u.get('estimated') else ''}"),
            ("Model calls / cache hits", f"{u.get('calls', 0)} / {u.get('cache_hits', 0)}")]
    W.w("| Item | Value |", "|---|---|", *[f"| {a} | {b} |" for a, b in rows], "")
    if facts.get("events"):
        W.w("**Provider events:** " + "; ".join(esc(e) for e in facts["events"][:8]), "")
    if pl and pl.skipped:
        names = sorted({doc.sections[s].label + " " + doc.sections[s].title for c in pl.skipped for s in c.secs})
        W.w("<details><summary>Sections not sent to the model (read these yourself if they matter)</summary>", "",
            *[f"- {esc(n)}" for n in names[:80]], "", "</details>", "")
    uncited = [p for p in range(1, (doc.pages or 0) + 1) if p not in W.used_pages]
    if uncited and len(uncited) < (doc.pages or 0):
        W.w(f"Pages with no fact in this guide: {_ranges(uncited)}.", "")

    # 20 Final check ---------------------------------------------------------
    head(W, "Final Check Against the Spec")
    if fc:
        probs = sorted((p for p in fc.get("problems", []) if p["sev"] != "low"), key=lambda p: SEV_ORDER.get(p["sev"], 3))
        notes = [p for p in fc.get("problems", []) if p["sev"] == "low"]
        W.w("Before this guide was written, every dependency, transition, priority and error, every register layout and "
            "every quoted or \"no rule found\" finding was checked against the spec text it cites. Facts found wrong or "
            "unsupported are listed here and left out of the quiz; check them in the spec before relying on them.", "",
            "| Check | Result |", "|---|---|",
            f"| Facts checked | {fc.get('claims', 0)} |",
            f"| Checked by the model against the cited lines | " + (f"{fc['ok']} ok, {fc['wrong']} wrong, {len(fc['unclear'])} unclear |"
                                                                   if fc.get("model") else "not run (no model, or no answer) |"),
            f"| Problems | {len(probs)} ({', '.join(f'{v} {k}' for k, v in Counter(p['sev'] for p in probs).items()) or 'none'}) |",
            f"| Notes (citation points elsewhere, finding probably an extraction miss) | {len(notes)} |", "")
        if probs:
            W.w("| Severity | Kind | Fact or finding | Problem | Source |", "|---|---|---|---|---|",
                *[f"| {p['sev']} | {p['kind']} | {esc(p['what'])} | {esc(p['issue'])} | {W.cite(p['s'])} |" for p in probs], "")
        if notes:
            W.w(f"<details><summary>{len(notes)} notes</summary>", "", "| Kind | Fact or finding | Note | Source |", "|---|---|---|---|",
                *[f"| {p['kind']} | {esc(p['what'])} | {esc(p['issue'])} | {W.cite(p['s'])} |" for p in notes], "", "</details>", "")
        if fc.get("unclear"):
            W.w(f"<details><summary>{len(fc['unclear'])} facts the cited lines do not settle (check by hand)</summary>", "",
                "| Kind | Fact | Model's note | Source |", "|---|---|---|---|",
                *[f"| {u['kind']} | {esc(u['what'])} | {esc(u['why'])} | {W.cite(u['s'])} |" for u in fc["unclear"]], "", "</details>", "")
    else:
        W.w("_Final check not run._", "")

    guide = out / "SPEC_GUIDE.md"
    guide.write_text("\n".join(W.md).rstrip() + "\n", encoding="utf-8")
    return guide


def _hlink(hid: str) -> str:
    return f"[{hid}](#{hid.lower()})"


def _load_answers(paths) -> dict[str, dict]:
    """Answers typed into hidden_info.csv (Key, Answer, Status columns) survive re-runs."""
    out: dict[str, dict] = {}
    for p in paths:
        try:
            rows = list(csv.DictReader(io.StringIO(Path(p).read_text(encoding="utf-8-sig"))))
        except (OSError, UnicodeDecodeError, csv.Error):
            continue
        for r in rows:
            key, ans = (r.get("Key") or "").strip(), (r.get("Answer") or "").strip()
            if key and (ans or (r.get("Status") or "").strip() not in ("", "open")):
                out[key] = {"answer": ans, "status": (r.get("Status") or "").strip() or "answered"}
    return out


def _scen_csv(scen: list[dict], cite) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["ID", "Kind", "Scenario", "Why it is hidden in the spec", "Signals/registers/states", "Open questions", "Spec reference"])
    for x in scen:
        w.writerow([x["id"], x["kind"], x["t"], x["why"], ", ".join(e for e in x["ents"] if e), ", ".join(x["h"]), cite(x["s"])])
    return buf.getvalue()


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", s.lower()).strip("-")


def _gaps_csv(gaps: list[dict], cite) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["ID", "Severity", "Category", "Finding", "Why it matters for verification", "Question to ask",
                "Scenarios to consider", "Signals/registers/states", "Spec reference", "Found by", "Answer", "Status", "Key"])
    for i, g in enumerate(gaps, 1):
        w.writerow([g.get("id", f"H-{i:02d}"), g["sev"], g["cat"], g["t"], g["why"], g.get("q", ""), g["scen"],
                    ", ".join(g.get("ents", [])), cite(g.get("s", [])), g.get("by", "check"), g.get("answer", ""),
                    g.get("status", "open"), g.get("key", "")])
    return buf.getvalue()


def _all_gaps(facts: dict) -> list[dict]:
    """Code checks + cross-check + issues the model raised while reading, de-duplicated, high first."""
    out = list(facts.get("gaps", []))
    sev_of = {"CONTRADICTION": "high", "MISSING": "medium", "AMBIGUITY": "medium"}
    for x in facts.get("issues", []):
        out.append({"cat": x.get("topic", "other") if x.get("k") != "CONTRADICTION" else "contradiction",
                    "sev": sev_of.get(x.get("k"), "medium"), "t": x.get("t", ""), "q": x.get("q", ""), "s": x.get("s", []), "by": "model"})
    res: list[dict] = []
    for g in out:  # code checks come first, so on a duplicate their more specific wording is kept
        if not any(_same_issue(g, h) for h in res):
            res.append(g)
    res.sort(key=lambda g: SEV_ORDER.get(g["sev"], 3))
    return res


STOP = set("the a an of to in is are be and or if it its this that what which when whether not no does do spec stated "
           "described say says how is was any".split())


def _words(g: dict) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9_]+", (g["t"] + " " + g.get("q", "")).lower()) if w not in STOP and len(w) > 2}


def _names(g: dict) -> set[str]:
    return set(re.findall(r"\b[a-z]+_[a-z0-9_]+\b|\b[A-Z][A-Z0-9_]{2,}(?:\.[A-Z0-9_]+)?\b", g["t"] + " " + g.get("q", "")))


def _same_issue(a: dict, b: dict) -> bool:
    if re.sub(r"\W+", " ", a["t"].lower())[:70] == re.sub(r"\W+", " ", b["t"].lower())[:70]:
        return True
    if a.get("by", "check") == "check" and b.get("by", "check") == "check":
        return False  # each code check asks a different question; only model findings can repeat them
    na, nb = _names(a), _names(b)
    if na and nb and not (na & nb):  # same wording, different signals: different findings
        return False
    if len(na & nb) >= 2 and (a["cat"] == b["cat"] or {a["cat"], b["cat"]} <= {"protocol", "backpressure"} or "contradiction" in (a["cat"], b["cat"])):
        return True
    wa, wb = _words(a), _words(b)
    return bool(wa and wb) and len(wa & wb) / len(wa | wb) >= 0.3


def _quiz_csv(quiz: list[dict], cite) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["ID", "Kind", "Question", "A", "B", "C", "D", "Answer", "Explanation", "Spec reference"])
    for x in quiz:
        w.writerow([x["id"], x["kind"], x["q"], *(x["opts"] + [""] * 4)[:4], "ABCD"[x["ans"]], x["why"], cite(x["s"])])
    return buf.getvalue()


def _ranges(nums: list[int]) -> str:
    out, start, prev = [], None, None
    for n in nums:
        if start is None:
            start = prev = n
        elif n == prev + 1:
            prev = n
        else:
            out.append(f"{start}-{prev}" if start != prev else str(start))
            start = prev = n
    if start is not None:
        out.append(f"{start}-{prev}" if start != prev else str(start))
    return ", ".join(out)
