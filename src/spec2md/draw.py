"""A tiny vector scene with two renderers: SVG (static diagrams) and Pillow (GIF frames).

One description of a picture -> identical SVG and raster output, on any OS, with no browser.
"""
from __future__ import annotations

import html
import math
from functools import lru_cache

# Colour-blind-safe palette (Okabe-Ito based), readable in light themes.
INK, MUTED, GRID, PANEL, WHITE = "#1f2937", "#6b7280", "#e5e7eb", "#f8fafc", "#ffffff"
BLUE, ORANGE, GREEN, RED, PURPLE, TEAL, PINK, OLIVE = ("#0072b2", "#d55e00", "#009e73", "#c0392b",
                                                     "#7b4fa0", "#0098a6", "#cc79a7", "#8a8f2a")
GROUP_COLORS = [BLUE, GREEN, ORANGE, PURPLE, PINK, TEAL, OLIVE, "#56b4e9"]
HILITE = "#e69f00"


def tint(hex_color: str, amount: float = 0.85) -> str:
    """Mix a colour with white (amount=1 -> white)."""
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    r, g, b = (round(c + (255 - c) * amount) for c in (r, g, b))
    return f"#{r:02x}{g:02x}{b:02x}"


def rgb(hex_color: str) -> tuple[int, int, int]:
    return tuple(int(hex_color[i:i + 2], 16) for i in (1, 3, 5))  # type: ignore[return-value]


FONT_FILES = {
    (False, False): ["DejaVuSans.ttf", "arial.ttf", "Arial.ttf", "segoeui.ttf", "LiberationSans-Regular.ttf",
                     "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "C:/Windows/Fonts/arial.ttf",
                     "/System/Library/Fonts/Supplemental/Arial.ttf", "/Library/Fonts/Arial.ttf"],
    (True, False): ["DejaVuSans-Bold.ttf", "arialbd.ttf", "Arial Bold.ttf", "segoeuib.ttf", "LiberationSans-Bold.ttf",
                    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "C:/Windows/Fonts/arialbd.ttf",
                    "/System/Library/Fonts/Supplemental/Arial Bold.ttf"],
    (False, True): ["DejaVuSansMono.ttf", "consola.ttf", "cour.ttf", "LiberationMono-Regular.ttf",
                    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", "C:/Windows/Fonts/consola.ttf",
                    "/System/Library/Fonts/Menlo.ttc"],
}
FONT_FILES[(True, True)] = FONT_FILES[(False, True)]


@lru_cache(maxsize=64)
def font(size: float, bold: bool = False, mono: bool = False):
    from PIL import ImageFont
    for name in FONT_FILES[(bold, mono)] + FONT_FILES[(False, False)]:
        try:
            return ImageFont.truetype(name, max(6, int(round(size))))
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=max(6, int(size)))
    except TypeError:
        return ImageFont.load_default()


def text_w(s: str, size: float = 12, bold: bool = False, mono: bool = False) -> float:
    try:
        return font(size, bold, mono).getlength(s)
    except Exception:  # noqa: BLE001
        return len(s) * size * 0.6


def quad(p0, c, p1, n: int = 24) -> list[tuple[float, float]]:
    """Sample a quadratic Bezier curve as a polyline (same points for both renderers)."""
    pts = []
    for i in range(n + 1):
        t = i / n
        x = (1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * c[0] + t * t * p1[0]
        y = (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * c[1] + t * t * p1[1]
        pts.append((x, y))
    return pts


def along(pts, frac: float) -> tuple[float, float]:
    """Point at a fraction of a polyline's length (for moving tokens in animations)."""
    segs = [math.dist(a, b) for a, b in zip(pts, pts[1:])]
    total = sum(segs) or 1
    target = total * max(0.0, min(1.0, frac))
    for (a, b), L in zip(zip(pts, pts[1:]), segs):
        if target <= L and L:
            t = target / L
            return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
        target -= L
    return pts[-1]


class Scene:
    def __init__(self, w: float, h: float, bg: str = WHITE):
        self.w, self.h, self.bg = w, h, bg
        self.items: list[tuple] = []

    # -- primitives ---------------------------------------------------------
    def rect(self, x, y, w, h, fill=None, stroke=None, sw=1.0, rx=0, dash=None, title=None):
        self.items.append(("rect", x, y, w, h, fill, stroke, sw, rx, dash, title))

    def line(self, pts, color=INK, sw=1.5, dash=None, arrow=False, arrow_start=False):
        self.items.append(("line", [tuple(p) for p in pts], color, sw, dash, arrow, arrow_start))

    def circle(self, cx, cy, r, fill=None, stroke=None, sw=1.0):
        self.items.append(("circle", cx, cy, r, fill, stroke, sw))

    def poly(self, pts, fill=None, stroke=None, sw=1.0):
        self.items.append(("poly", [tuple(p) for p in pts], fill, stroke, sw))

    def text(self, x, y, s, size=12, color=INK, anchor="start", bold=False, mono=False, italic=False):
        self.items.append(("text", x, y, str(s), size, color, anchor, bold, mono, italic))

    def label(self, x, y, s, size=10, color=INK, bg=WHITE, pad=3, bold=False, mono=False):
        """Text centred on (x, y) with a background box so it stays readable over lines."""
        w = text_w(s, size, bold, mono)
        self.rect(x - w / 2 - pad, y - size * 0.75 - pad + 1, w + 2 * pad, size + 2 * pad - 1, fill=bg, rx=3)
        self.text(x, y + size * 0.35, s, size, color, "middle", bold, mono)

    # -- SVG ------------------------------------------------------------------
    def to_svg(self) -> str:
        out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.w:.0f}" height="{self.h:.0f}" '
               f'viewBox="0 0 {self.w:.0f} {self.h:.0f}" font-family="DejaVu Sans, Segoe UI, Arial, Helvetica, sans-serif">',
               f'<rect width="100%" height="100%" fill="{self.bg}"/>']
        for it in self.items:
            k = it[0]
            if k == "rect":
                _, x, y, w, h, fill, stroke, sw, rx, dash, title = it
                a = f'x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="{rx}" fill="{fill or "none"}"'
                if stroke:
                    a += f' stroke="{stroke}" stroke-width="{sw}"' + (f' stroke-dasharray="{dash}"' if dash else "")
                out.append(f"<rect {a}>" + (f"<title>{html.escape(title)}</title>" if title else "") + "</rect>")
            elif k == "line":
                _, pts, color, sw, dash, arrow, arrow_start = it
                d = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
                out.append(f'<polyline points="{d}" fill="none" stroke="{color}" stroke-width="{sw}" '
                           f'stroke-linejoin="round" stroke-linecap="round"' + (f' stroke-dasharray="{dash}"' if dash else "") + "/>")
                for on, (a, b) in ((arrow, (pts[-2], pts[-1])), (arrow_start, (pts[1], pts[0]))):
                    if on and len(pts) >= 2:
                        head = _arrow_head(a, b, 4 + sw * 2.2)
                        out.append(f'<polygon points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in head)}" fill="{color}"/>')
            elif k == "circle":
                _, cx, cy, r, fill, stroke, sw = it
                out.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="{fill or "none"}"'
                           + (f' stroke="{stroke}" stroke-width="{sw}"' if stroke else "") + "/>")
            elif k == "poly":
                _, pts, fill, stroke, sw = it
                out.append(f'<polygon points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in pts)}" fill="{fill or "none"}"'
                           + (f' stroke="{stroke}" stroke-width="{sw}"' if stroke else "") + "/>")
            elif k == "text":
                _, x, y, s, size, color, anchor, bold, mono, italic = it
                a = f'x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{color}" text-anchor="{anchor}"'
                if bold:
                    a += ' font-weight="bold"'
                if italic:
                    a += ' font-style="italic"'
                if mono:
                    a += ' font-family="DejaVu Sans Mono, Consolas, Menlo, monospace"'
                out.append(f"<text {a}>{html.escape(s)}</text>")
        out.append("</svg>")
        return "\n".join(out)

    # -- raster ---------------------------------------------------------------
    def to_image(self, scale: float = 1.0, supersample: int = 2):
        """Draw at 2x and downsample: smooth lines and text without any external renderer."""
        from PIL import Image, ImageDraw
        k = scale * supersample
        img = Image.new("RGB", (max(1, int(self.w * k)), max(1, int(self.h * k))), rgb(self.bg))
        d = ImageDraw.Draw(img)
        P = lambda p: (p[0] * k, p[1] * k)  # noqa: E731
        for it in self.items:
            kind = it[0]
            if kind == "rect":
                _, x, y, w, h, fill, stroke, sw, rx, dash, _ = it
                box = [x * k, y * k, (x + w) * k, (y + h) * k]
                if dash and stroke:
                    if fill:
                        d.rounded_rectangle(box, radius=rx * k, fill=rgb(fill))
                    _dashed(d, [P(p) for p in _round_rect_path(x, y, w, h, rx)], rgb(stroke), max(1, int(sw * k)), dash, k)
                else:
                    d.rounded_rectangle(box, radius=rx * k, fill=rgb(fill) if fill else None,
                                        outline=rgb(stroke) if stroke else None, width=max(1, int(sw * k)) if stroke else 0)
            elif kind == "line":
                _, pts, color, sw, dash, arrow, arrow_start = it
                sp = [P(p) for p in pts]
                width = max(1, int(round(sw * k)))
                if dash:
                    _dashed(d, sp, rgb(color), width, dash, k)
                else:
                    d.line(sp, fill=rgb(color), width=width, joint="curve")
                for on, (a, b) in ((arrow, (pts[-2], pts[-1])), (arrow_start, (pts[1], pts[0]))):
                    if on and len(pts) >= 2:
                        d.polygon([P(p) for p in _arrow_head(a, b, 4 + sw * 2.2)], fill=rgb(color))
            elif kind == "circle":
                _, cx, cy, r, fill, stroke, sw = it
                d.ellipse([(cx - r) * k, (cy - r) * k, (cx + r) * k, (cy + r) * k], fill=rgb(fill) if fill else None,
                          outline=rgb(stroke) if stroke else None, width=max(1, int(sw * k)) if stroke else 0)
            elif kind == "poly":
                _, pts, fill, stroke, sw = it
                d.polygon([P(p) for p in pts], fill=rgb(fill) if fill else None, outline=rgb(stroke) if stroke else None)
            elif kind == "text":
                _, x, y, s, size, color, anchor, bold, mono, italic = it
                f = font(size * k, bold, mono)
                anc = {"start": "ls", "middle": "ms", "end": "rs"}[anchor]
                try:
                    d.text((x * k, y * k), s, fill=rgb(color), font=f, anchor=anc)
                except (ValueError, TypeError):  # bitmap fallback font: no anchors
                    tw = text_w(s, size, bold, mono) * k
                    off = {"start": 0, "middle": tw / 2, "end": tw}[anchor]
                    d.text((x * k - off, y * k - size * k), s, fill=rgb(color), font=f)
        if supersample > 1:
            img = img.resize((max(1, int(self.w * scale)), max(1, int(self.h * scale))), Image.LANCZOS)
        return img


def _round_rect_path(x, y, w, h, r):
    r = max(0.0, min(r, w / 2, h / 2))
    if not r:
        return [(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)]
    pts = []
    for cx, cy, a0 in ((x + w - r, y + r, -90), (x + w - r, y + h - r, 0), (x + r, y + h - r, 90), (x + r, y + r, 180)):
        for i in range(7):
            a = math.radians(a0 + 15 * i)
            pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts + [pts[0]]


def _arrow_head(a, b, size):
    ang = math.atan2(b[1] - a[1], b[0] - a[0])
    return [b, (b[0] - size * math.cos(ang - 0.42), b[1] - size * math.sin(ang - 0.42)),
            (b[0] - size * math.cos(ang + 0.42), b[1] - size * math.sin(ang + 0.42))]


def _dashed(d, pts, color, width, dash, k):
    on, off = (float(x) * k for x in str(dash).replace(",", " ").split()[:2])
    pos, drawing = 0.0, True
    for a, b in zip(pts, pts[1:]):
        L = math.dist(a, b)
        t = 0.0
        while t < L:
            seg = (on if drawing else off) - pos
            t2 = min(L, t + seg)
            if drawing:
                d.line([(a[0] + (b[0] - a[0]) * t / L, a[1] + (b[1] - a[1]) * t / L),
                        (a[0] + (b[0] - a[0]) * t2 / L, a[1] + (b[1] - a[1]) * t2 / L)], fill=color, width=width)
            pos += t2 - t
            t = t2
            if pos >= (on if drawing else off) - 1e-6:
                pos, drawing = 0.0, not drawing


def save_gif(frames, path, ms=900, colors=64):
    """Frames are PIL images. Palette per frame; loops forever; shrinks once if over 1 MB."""
    from PIL import Image
    path.parent.mkdir(parents=True, exist_ok=True)
    durations = ms if isinstance(ms, list) else [ms] * len(frames)

    def write(fr, ncol):
        pal = [f.convert("P", palette=Image.ADAPTIVE, colors=ncol) for f in fr]
        pal[0].save(path, save_all=True, append_images=pal[1:], duration=durations, loop=0, optimize=True, disposal=2)

    write(frames, colors)
    if path.stat().st_size > 1_000_000:
        small = [f.resize((f.width * 3 // 4, f.height * 3 // 4)) for f in frames]
        write(small, 32)
    return path
