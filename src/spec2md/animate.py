"""Stage 5 (optional, --animate): looping GIF walkthroughs built from the same scenes as the SVGs.

  fsm_gif     golden path: the current state glows, then a token travels the transition;
              the caption says which condition moves it on
  flow_gif    transaction flow: a token moves block to block along the main data path
  timing_gif  a cursor steps cycle by cycle; the caption explains what changes and when
              a transfer happens
Small (flat colours, adaptive palette), loop forever, < 1 MB.
"""
from __future__ import annotations

from pathlib import Path

from . import diagrams as D
from .draw import save_gif

STEP_MS, MOVE_MS = 1300, 230


def _path_from_reset(f: dict) -> list[str]:
    names = [s["n"] for s in f["states"]]
    cur = f.get("reset") or names[0]
    path, seen = [cur], {cur}
    for _ in range(len(names)):
        nxt = next((t["t"] for t in f["tr"] if t["f"] == cur and t["t"] not in seen), None)
        if not nxt:
            break
        path.append(nxt)
        seen.add(nxt)
        cur = nxt
    return path


def fsm_gif(f: dict, out: Path, cite: str = "") -> Path | None:
    path = (f.get("path") or [])[:12]
    if len(path) < 2:
        path = _path_from_reset(f)[:12]
    if len(path) < 2:
        return None
    frames, durations = [], []
    for i, st in enumerate(path):
        nxt = path[i + 1] if i + 1 < len(path) else None
        ti = next((k for k, t in enumerate(f["tr"]) if t["f"] == st and t["t"] == nxt), None) if nxt else None
        cond = f["tr"][ti].get("c", "") if ti is not None else ""
        desc = next((s.get("d", "") for s in f["states"] if s["n"] == st), "")
        cap = f"Step {i + 1}/{len(path)}  {st}" + (f": {desc}" if desc else "")
        frames.append(D.fsm(f, hl_state=st, caption=cap, cite=cite).to_image())
        durations.append(STEP_MS)
        if ti is not None:
            move = f"{st} → {nxt}" + (f"   when {cond}" if cond else "")
            for dot in (0.2, 0.5, 0.8):
                frames.append(D.fsm(f, hl_state=st, hl_edge=ti, dot=dot, caption=move, cite=cite).to_image())
                durations.append(MOVE_MS if dot < 0.8 else MOVE_MS * 3)
    return save_gif(frames, out, durations)


def flow_gif(blocks, links, ports, title: str, flow: list[str] | None, out: Path, colors=None) -> Path | None:
    idx = D.flow_path(blocks, links, flow)
    if not idx:
        return None
    frames, durations = [], []
    for step, i in enumerate(idx, 1):
        l = links[i]
        cap = f"Step {step}/{len(idx)}  {l['f']} → {l['t']}" + (f": {l['l']}" if l.get("l") else "")
        frames.append(D.architecture(blocks, links, ports, title, hl_nodes={l["f"]}, caption=cap, colors=colors).to_image())
        durations.append(STEP_MS)
        for dot in (0.2, 0.5, 0.8):
            frames.append(D.architecture(blocks, links, ports, title, hl_nodes={l["f"]}, hl_edge=i, dot=dot,
                                         caption=cap, colors=colors).to_image())
            durations.append(MOVE_MS)
    last = links[idx[-1]]["t"]
    frames.append(D.architecture(blocks, links, ports, title, hl_nodes={last}, caption=f"Done: data reaches {last}",
                                 colors=colors).to_image())
    durations.append(STEP_MS * 2)
    return save_gif(frames, out, durations)


def timing_gif(wd: dict, out: Path, colors=None) -> Path | None:
    if not wd.get("signal"):
        return None
    notes = D.timing_notes(wd)
    xf = D.transfers(wd)
    frames, durations = [], []
    for c in range(min(len(notes), 24)):
        frames.append(D.timing(wd, cursor=c, caption=notes[c], colors=colors).to_image())
        durations.append(1700 if c in xf else 1100)
    return save_gif(frames, out, durations)


def quiz_card(q: dict, out: Path, cite: str = "", fsm: dict | None = None, animate: bool = False) -> Path | None:
    """A quiz card image. Static (.png): the answer, with the walked path on the state machine for state-machine
    questions. Animated (.gif): the question, then a token walking the path, then the answer; the card stays on top
    so the question is readable the whole time."""
    from PIL import Image
    walk = q.get("walk")
    sub = None
    if walk and fsm:  # every state for context, but only the transitions the question walks
        sub = {"name": fsm.get("name"), "states": fsm["states"], "tr": walk["tr"], "path": walk["path"], "reset": ""}
    w = max(900, D.fsm(sub).w) if sub else 900  # the card spans the state machine drawn under it
    ask, ans = D.quiz_card(q, False, cite, w), D.quiz_card(q, True, cite, w)
    shots = [(ask, None, 3200)]
    if sub:
        shots[0] = (ask, D.fsm(sub, hl_state=walk["path"][0], caption=f"Start in {walk['path'][0]}"), 3200)
        for i, t in enumerate(sub["tr"]):
            move = f"{t['f']} → {t['t']}   when {t.get('c', '')}"
            for dot in (0.2, 0.5, 0.8):
                shots.append((ask, D.fsm(sub, hl_state=t["f"], hl_edge=i, dot=dot, caption=move), MOVE_MS if dot < 0.8 else MOVE_MS * 4))
        end = walk["path"][-1]
        shots.append((ans, D.fsm(sub, hl_state=end, caption=f"Ends in {end}"), 4500))
    else:
        shots.append((ans, None, 4500))
    if not animate:
        shots = shots[-1:]
    imgs = [(c.to_image(), f.to_image() if f is not None else None, ms) for c, f, ms in shots]
    w = max(max(c.width, f.width if f else 0) for c, f, _ in imgs)
    h = max(c.height for c, _, _ in imgs) + max((f.height for _, f, _ in imgs if f), default=0)
    frames = []
    for c, f, _ in imgs:
        fr = Image.new("RGB", (w, h), "white")
        fr.paste(c, ((w - c.width) // 2, 0))
        if f is not None:
            fr.paste(f, ((w - f.width) // 2, h - f.height))
        frames.append(fr)
    if not animate:
        out.parent.mkdir(parents=True, exist_ok=True)
        frames[0].save(out, optimize=True)
        return out
    return save_gif(frames, out, [ms for _, _, ms in imgs])
