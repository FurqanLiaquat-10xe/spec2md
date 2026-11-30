"""Stage 5 (optional, --animate): small looping GIFs drawn with Pillow.

No browser and no model: frames are drawn directly from the facts.
  - FSM golden path: one state + its outgoing transition highlighted per frame
  - Timing cursor:   a cycle cursor sweeping the timing diagram
Each GIF is capped at 12 frames and checked against a 1 MB limit.
"""
from __future__ import annotations

import math
from pathlib import Path

from .render import _font, wave_image

MAX_BYTES = 1_000_000
INK, DIM, HI, HI_FILL, BG = (31, 59, 87), (180, 190, 200), (214, 96, 36), (255, 236, 214), (255, 255, 255)


def _layout(names: list[str], W: int, H: int) -> dict[str, tuple[int, int]]:
    cx, cy = W // 2, H // 2 + 10
    rx, ry = W // 2 - 90, H // 2 - 70
    n = len(names)
    return {nm: (int(cx + rx * math.cos(2 * math.pi * i / n - math.pi / 2)),
                 int(cy + ry * math.sin(2 * math.pi * i / n - math.pi / 2))) for i, nm in enumerate(names)}


def _arrow(d, p0, p1, r, color, width):
    (x0, y0), (x1, y1) = p0, p1
    ang = math.atan2(y1 - y0, x1 - x0)
    # Offset sideways a little so A->B and B->A do not overlap.
    ox, oy = -math.sin(ang) * 6, math.cos(ang) * 6
    sx, sy = x0 + r * math.cos(ang) + ox, y0 + r * math.sin(ang) + oy
    ex, ey = x1 - r * math.cos(ang) + ox, y1 - r * math.sin(ang) + oy
    d.line([(sx, sy), (ex, ey)], fill=color, width=width)
    for side in (0.45, -0.45):
        d.line([(ex, ey), (ex - 12 * math.cos(ang + side), ey - 12 * math.sin(ang + side))], fill=color, width=width)


def _fsm_frame(f: dict, pos, active: str | None, edge: tuple | None, step: str, W: int, H: int):
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    font, small = _font(13), _font(12)
    d.text((14, 10), f"{f.get('name') or 'State machine'}: golden path", fill=INK, font=_font(15))
    longest = max((d.textlength(s["n"][:12], font=font) for s in f["states"]), default=40)
    r = int(max(34, longest / 2 + 10))
    for t in f["tr"]:
        if t["f"] == t["t"]:
            x, y = pos[t["f"]]
            hot = edge == (t["f"], t["t"])
            d.ellipse([x - 14, y - r - 22, x + 14, y - r + 4], outline=HI if hot else DIM, width=3 if hot else 1)
            continue
        hot = edge == (t["f"], t["t"])
        _arrow(d, pos[t["f"]], pos[t["t"]], r, HI if hot else DIM, 3 if hot else 1)
    for st in f["states"]:
        x, y = pos[st["n"]]
        on = st["n"] == active
        d.ellipse([x - r, y - r, x + r, y + r], fill=HI_FILL if on else (255, 244, 214) if st["n"] == f.get("reset") else BG,
                  outline=HI if on else INK, width=4 if on else 2)
        label = st["n"] if len(st["n"]) <= 12 else st["n"][:11] + "…"
        tw = d.textlength(label, font=font)
        d.text((x - tw / 2, y - 8), label, fill=INK, font=font)
    if f.get("reset") in pos:
        x, y = pos[f["reset"]]
        d.ellipse([x - r - 26, y - 5, x - r - 16, y + 5], fill=INK)
        d.line([(x - r - 16, y), (x - r, y)], fill=INK, width=2)
    d.rectangle([0, H - 34, W, H], fill=(240, 244, 248))
    d.text((14, H - 26), step[:95], fill=INK, font=small)
    return img


def fsm_gif(f: dict, out: Path, W: int = 720, H: int = 480) -> Path | None:
    names = [s["n"] for s in f["states"]]
    path = f.get("path") or []
    if len(path) < 2:  # no path given: follow transitions from reset, first unvisited edge each time
        cur = f.get("reset") or names[0]
        path, seen = [cur], {cur}
        for _ in range(len(names)):
            nxt = next((t["t"] for t in f["tr"] if t["f"] == cur and t["t"] not in seen), None)
            if not nxt:
                break
            path.append(nxt)
            seen.add(nxt)
            cur = nxt
    path = path[:12]
    if len(path) < 2:
        return None
    pos = _layout(names, W, H)
    frames = []
    for i, st in enumerate(path):
        nxt = path[i + 1] if i + 1 < len(path) else None
        cond = next((t.get("c", "") for t in f["tr"] if t["f"] == st and t["t"] == nxt), "") if nxt else ""
        step = f"Step {i + 1}/{len(path)}: {st}" + (f"  ->  {nxt}" + (f"  when {cond}" if cond else "") if nxt else "  (end of path)")
        frames.append(_fsm_frame(f, pos, st, (st, nxt) if nxt else None, step, W, H))
    return _save(frames, out, 1400)


def timing_gif(wd: dict, out: Path, notes: list[str] | None = None) -> Path | None:
    if not wd.get("signal"):
        return None
    n = min(len(wd["signal"][0]["wave"]), 12)
    frames = [wave_image(wd, cursor=i, caption=(notes[i] if notes and i < len(notes) else f"cycle {i}")) for i in range(n)]
    return _save(frames, out, 900)


def _save(frames, out: Path, ms: int) -> Path | None:
    out.parent.mkdir(parents=True, exist_ok=True)
    pal = [fr.convert("P", palette=1, colors=32) for fr in frames]  # 1 = ADAPTIVE
    pal[0].save(out, save_all=True, append_images=pal[1:], duration=ms, loop=0, optimize=True)
    if out.stat().st_size > MAX_BYTES:  # shrink once
        small = [fr.resize((fr.width * 2 // 3, fr.height * 2 // 3)).convert("P", palette=1, colors=16) for fr in frames]
        small[0].save(out, save_all=True, append_images=small[1:], duration=ms, loop=0, optimize=True)
    return out
