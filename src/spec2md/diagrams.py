"""Diagram builders. Each returns a draw.Scene, so the same picture becomes SVG or a GIF frame.

  interface_symbol  block symbol: every port as a pin, grouped and coloured by interface
  architecture      internal blocks, external endpoints, data/control links, pins per block
  fsm               layered state diagram from the reset state; reset/normal/error colours
  timing            waveforms with transfer cycles marked and per-cycle notes
  register          bitfield layout coloured by access type
  dependencies      signals, register fields, events and errors with typed relations
"""
from __future__ import annotations

import re
from collections import defaultdict

from .draw import (BLUE, GREEN, GRID, GROUP_COLORS, HILITE, INK, MUTED, ORANGE, PANEL, PURPLE, RED, TEAL, WHITE,
                   Scene, along, quad, text_w, tint)

CLOCK_RX = re.compile(r"(^|_)(clk|clock|ck)($|_|\d)", re.I)
LOW_RX = re.compile(r"(_n|_b|_l|_bar|n)$")
RESET_RX = re.compile(r"(^|_)(rst|reset|rstn|resetn|rst_n|reset_n)($|_)", re.I)
RESERVED = re.compile(r"^(rsvd|reserved|res|-|wpri|0)$", re.I)  # WPRI and "0" name reserved slots in RISC-V
ERROR_RX = re.compile(r"err|fault|fail|abort|illegal|overflow|underflow|timeout|panic|trap", re.I)  # not "halt": halted is a normal state in debug specs


def group_colors(sigs: list[dict]) -> dict[str, str]:
    out: dict[str, str] = {}
    for s in sigs:
        g = s.get("g") or "Other"
        if g not in out:
            out[g] = "#5b6675" if g.lower().startswith("clock") else GROUP_COLORS[len([k for k in out if not k.lower().startswith("clock")]) % len(GROUP_COLORS)]
    return out


def _fit(s: str, width: float, size: float, bold=False, mono=False) -> str:
    if text_w(s, size, bold, mono) <= width:
        return s
    while len(s) > 1 and text_w(s + "…", size, bold, mono) > width:
        s = s[:-1]
    return s + "…"


def _wrap(s: str, width: float, size: float, max_lines: int = 2) -> list[str]:
    words, lines, cur = (s or "").split(), [], ""
    for w in words:
        nxt = (cur + " " + w).strip()
        if text_w(nxt, size) <= width:
            cur = nxt
        else:
            if cur:
                lines.append(cur)
            cur = w
        if len(lines) == max_lines:
            break
    if cur and len(lines) < max_lines:
        lines.append(cur)
    if len(lines) == max_lines and " ".join(lines) != " ".join(words):
        lines[-1] = _fit(lines[-1] + " …", width, size)
    return lines


def _width_label(w: str) -> str:
    w = str(w or "").strip()
    return "" if w in ("", "1", "1?", "?") else w


def _caption(sc: Scene, caption: str) -> None:
    if caption:
        sc.rect(0, sc.h - 40, sc.w, 40, fill="#111827")
        sc.text(16, sc.h - 15, _fit(caption, sc.w - 32, 13), 13, WHITE)


# ---------------------------------------------------------------------------
# Interface block symbol
# ---------------------------------------------------------------------------
def interface_symbol(sigs: list[dict], title: str) -> Scene:
    colors = group_colors(sigs)
    groups: dict[str, list] = defaultdict(list)
    for s in sigs:
        groups[s.get("g") or "Other"].append(s)
    order = sorted(groups, key=lambda g: (0 if g.lower().startswith("clock") else 1, list(groups).index(g)))
    left = [(g, [s for s in groups[g] if s.get("dir") == "IN"]) for g in order]
    right = [(g, [s for s in groups[g] if s.get("dir") != "IN"]) for g in order]
    ROW, HEAD, GAP, PIN = 22, 20, 10, 92

    def height(side):
        return sum(HEAD + ROW * len(ss) + GAP for _, ss in side if ss)

    lw = max([text_w(s["n"], 11.5, mono=True) for _, ss in left for s in ss] + [60])
    rw = max([text_w(s["n"], 11.5, mono=True) for _, ss in right for s in ss] + [60])
    box_w = max(300, lw + rw + 110, text_w(title, 17, True) + 60)
    box_h = max(height(left), height(right)) + 78
    x0, top = 24 + PIN, 24
    legend_rows = (len(order) + 3) // 4
    sc = Scene(x0 + box_w + PIN + 24, top + box_h + 34 + legend_rows * 20)
    sc.rect(x0 + 4, top + 4, box_w, box_h, fill="#e9edf2", rx=10)          # soft shadow
    sc.rect(x0, top, box_w, box_h, fill=WHITE, stroke=INK, sw=2, rx=10)
    n_in = sum(len(ss) for _, ss in left)
    n_out = sum(len(ss) for _, ss in right)
    sc.text(x0 + box_w / 2, top + 30, title, 17, INK, "middle", bold=True)
    sc.text(x0 + box_w / 2, top + 48, f"{n_in} inputs · {n_out} outputs/bidirectional", 11, MUTED, "middle")

    for side, groups_side in (("L", left), ("R", right)):
        y = top + 66
        for g, ss in groups_side:
            if not ss:
                continue
            c = colors[g]
            edge_x = x0 if side == "L" else x0 + box_w
            sc.rect(edge_x - (0 if side == "L" else 5), y, 5, HEAD + ROW * len(ss) - 4, fill=c)
            sc.text(x0 + 14 if side == "L" else x0 + box_w - 14, y + 13, g.upper(), 9.5, c,
                    "start" if side == "L" else "end", bold=True)
            y += HEAD
            for s in ss:
                yy = y + ROW / 2
                name, wl = s["n"], _width_label(s.get("w"))
                clock = bool(CLOCK_RX.search(name))
                low = bool(LOW_RX.search(name)) and (RESET_RX.search(name) or name.endswith(("_n", "_b", "_l")))
                sc.rect(x0 if side == "L" else x0 + box_w - 160, y, 160, ROW, title=f"{name}: {s.get('d', '')}")
                if side == "L":
                    end = x0 - (9 if low else 0)
                    sc.line([(x0 - PIN, yy), (end, yy)], c, 2.2 if wl else 1.6, arrow=True)
                    if low:
                        sc.circle(x0 - 4.5, yy, 4.5, WHITE, INK, 1.4)
                    tx = x0 + 14
                    if clock:
                        sc.line([(x0, yy - 6), (x0 + 9, yy), (x0, yy + 6)], INK, 1.4)
                        tx += 10
                    sc.text(tx, yy + 4, name, 11.5, INK, "start", mono=True)
                    if wl:
                        mx = x0 - PIN / 2
                        sc.line([(mx - 5, yy + 6), (mx + 5, yy - 6)], c, 1.6)
                        sc.text(mx, yy - 6, wl, 9.5, c, "middle", bold=True)
                else:
                    bidir = s.get("dir") == "INOUT"
                    sc.line([(x0 + box_w, yy), (x0 + box_w + PIN, yy)], c, 2.2 if wl else 1.6, arrow=True, arrow_start=bidir)
                    sc.text(x0 + box_w - 14, yy + 4, name, 11.5, INK, "end", mono=True)
                    if wl:
                        mx = x0 + box_w + PIN / 2
                        sc.line([(mx - 5, yy + 6), (mx + 5, yy - 6)], c, 1.6)
                        sc.text(mx, yy - 6, wl, 9.5, c, "middle", bold=True)
                y += ROW
            y += GAP
    lx, ly = 24, top + box_h + 26
    for i, g in enumerate(order):
        cx = lx + (i % 4) * ((sc.w - 48) / 4)
        cy = ly + (i // 4) * 20
        sc.rect(cx, cy - 9, 14, 10, fill=colors[g], rx=2)
        sc.text(cx + 20, cy, _fit(g, (sc.w - 48) / 4 - 26, 10.5), 10.5, MUTED)
    return sc


# ---------------------------------------------------------------------------
# Architecture
# ---------------------------------------------------------------------------
def _layers(names: list[str], links: list[tuple[str, str]]) -> dict[str, int]:
    """Columns by longest path after removing feedback links (a DFS from the sources marks the
    links that close a loop). Without this, any loop pushes every block into the same column."""
    succ: dict[str, list[str]] = defaultdict(list)
    indeg: dict[str, int] = defaultdict(int)
    for f, t in links:
        if f in names and t in names and f != t and t not in succ[f]:
            succ[f].append(t)
            indeg[t] += 1
    order = sorted(names, key=lambda n: (indeg[n] > 0, -len(succ[n]), names.index(n)))
    state: dict[str, int] = {}
    back: set[tuple[str, str]] = set()

    def dfs(n):
        state[n] = 1
        for m in succ[n]:
            if state.get(m) == 1:
                back.add((n, m))
            elif m not in state:
                dfs(m)
        state[n] = 2
    for n in order:
        if n not in state:
            dfs(n)
    lay = {n: 0 for n in names}
    for _ in range(len(names)):
        changed = False
        for f in names:
            for t in succ[f]:
                if (f, t) not in back and lay[t] < lay[f] + 1:
                    lay[t] = lay[f] + 1
                    changed = True
        if not changed:
            break
    return lay


def _overlaps(box, boxes, pad=3):
    x0, y0, x1, y1 = box
    return any(x0 < b[2] + pad and x1 > b[0] - pad and y0 < b[3] + pad and y1 > b[1] - pad for b in boxes)


def architecture(blocks: list[dict], links: list[dict], ports: dict[str, list[dict]], title: str,
                 hl_nodes=(), hl_edge: int | None = None, dot: float | None = None, caption: str = "",
                 colors: dict | None = None, max_inline_labels: int = 8) -> Scene:
    """Block diagram that stays readable with many links:
    parallel links are merged; links that skip columns run in channels above the boxes;
    backward links run in channels below; labels are placed only where they hit no box and no
    other label, and with many links every edge gets a numbered badge explained in a legend."""
    colors = colors or {}
    internal = [b["n"] for b in blocks]
    low = {n.lower(): n for n in internal}
    norm = lambda n: low.get(n.lower(), n)  # noqa: E731
    # merge links with the same endpoints
    edges: list[dict] = []
    by_pair: dict[tuple, dict] = {}
    edge_of: dict[int, int] = {}
    for i, l in enumerate(links):
        f, t = norm(l["f"]), norm(l["t"])
        if f == t:
            continue
        e = by_pair.get((f, t))
        if e is None:
            e = {"f": f, "t": t, "labels": [], "ctrl": True, "idx": len(edges)}
            by_pair[(f, t)] = e
            edges.append(e)
        if l.get("l") and l["l"] not in e["labels"]:
            e["labels"].append(l["l"])
        e["ctrl"] = e["ctrl"] and l.get("k") == "ctrl"
        edge_of[i] = e["idx"]
    ext = []
    for e in edges:
        for n in (e["f"], e["t"]):
            if n not in internal and n not in ext:
                ext.append(n)
    lay = _layers(internal, [(e["f"], e["t"]) for e in edges])
    maxl = max(lay.values(), default=0)
    for n in ext:
        outs = sum(1 for e in edges if e["f"] == n)
        ins = sum(1 for e in edges if e["t"] == n)
        lay[n] = -1 if outs >= ins else maxl + 1
    desc = {b["n"]: b.get("d", "") for b in blocks}

    def size(n):
        pins = ports.get(n.lower(), []) if n in internal else []
        w = max(170, text_w(n, 13.5, True) + 40)
        h = 48 + (14 * len(_wrap(desc.get(n, ""), w - 20, 10.5))) + (13 * min(len(pins), 5) + (8 if pins else 0))
        return w, h

    cols: dict[int, list[str]] = defaultdict(list)
    for n in internal + ext:
        cols[lay[n]].append(n)
    keys = sorted(cols)
    col_index = {k: i for i, k in enumerate(keys)}
    ci = {n: col_index[lay[n]] for n in internal + ext}
    fwd = [e for e in edges if ci[e["t"]] > ci[e["f"]]]
    longs = [e for e in fwd if ci[e["t"]] - ci[e["f"]] > 1]
    backs = [e for e in edges if ci[e["t"]] <= ci[e["f"]]]
    badges = sum(1 for e in edges if e["labels"]) > max_inline_labels

    sizes = {n: size(n) for n in internal + ext}
    col_w = {k: max(sizes[n][0] for n in cols[k]) for k in keys}
    col_h = {k: sum(sizes[n][1] for n in cols[k]) + 40 * (len(cols[k]) - 1) for k in keys}
    H_in = max(col_h.values(), default=100)
    # gaps: room for the vertical runs that pass through them (and for inline labels)
    gap_runs = defaultdict(int)
    for e in fwd:
        gap_runs[ci[e["f"]]] += 1
        if e in longs:
            gap_runs[ci[e["t"]] - 1] += 1
    for e in backs:  # return links leave and enter through the gaps beside their boxes
        gap_runs[ci[e["f"]]] += 1
        gap_runs[ci[e["t"]] - 1] += 1
    label_room = 0 if badges else max([text_w(_fit(", ".join(e["labels"]), 170, 10), 10) + 40 for e in edges if e["labels"]] + [0])
    gaps = {i: max(110, label_room, 30 + 16 * gap_runs[i]) for i in range(len(keys))}
    M = 40
    TOP = 70 + (16 + 12 * len(longs) if longs else 0)
    pos, x = {}, M + (8 + 7 * len(backs) if backs else 0)
    for i, k in enumerate(keys):
        y = TOP + (H_in - col_h[k]) / 2
        for n in cols[k]:
            w, h = sizes[n]
            pos[n] = (x + (col_w[k] - w) / 2, y, w, h)
            y += h + 40
        x += col_w[k] + gaps[i]
    col_x = {}
    for n, (x0, y0, w, h) in pos.items():
        i = ci[n]
        col_x[i] = (min(col_x.get(i, (1e9, 0))[0], x0), max(col_x.get(i, (0, 0))[1], x0 + w))
    W = x - gaps[len(keys) - 1] + M + (8 + 7 * len(backs) if backs else 0)
    floor_y = TOP + H_in + 26
    legend_rows = ((len([e for e in edges if e["labels"]]) + 1) // 2) if badges else 0
    H = floor_y + 18 * len(backs) + 50 + (18 * legend_rows + 14 if legend_rows else 0) + (40 if caption else 0)
    sc = Scene(max(W, 560), H)
    sc.text(M, 32, title, 17, INK, bold=True)
    sc.text(M, 50, "Architecture and data flow", 11, MUTED)
    node_boxes = [(x0, y0, x0 + w, y0 + h) for x0, y0, w, h in pos.values()]
    inner = [pos[n] for n in internal]
    if inner:
        bx0 = min(p[0] for p in inner) - 22
        by0 = min(p[1] for p in inner) - 26
        bx1 = max(p[0] + p[2] for p in inner) + 22
        by1 = max(p[1] + p[3] for p in inner) + 18
        sc.rect(bx0, by0, bx1 - bx0, by1 - by0, fill=tint(BLUE, 0.95), stroke=tint(BLUE, 0.45), sw=1.5, rx=12, dash="7 5")
        sc.text(bx0 + 10, by1 - 6, "design boundary", 10, tint(BLUE, 0.2), italic=True)

    # port positions spread along each side
    side_slots: dict[tuple, list] = defaultdict(list)
    for e in edges:
        side_slots[(e["f"], "R")].append(e["idx"])
        side_slots[(e["t"], "L")].append(e["idx"])

    def slot(n, side, idx):
        x0, y0, w, h = pos[n]
        lst = side_slots[(n, side)]
        k = lst.index(idx) + 1 if idx in lst else 1
        if side in ("R", "L"):
            return (x0 + w if side == "R" else x0, y0 + h * k / (len(lst) + 1))
        return (x0 + w * k / (len(lst) + 1), y0 + h)

    gap_used = defaultdict(int)

    def gap_x(i):  # i = gap after column i (-1 = margin before the first column)
        gap_used[i] += 1
        if i < 0:
            return col_x[0][0] - 8 - 7 * gap_used[i]
        left = col_x[i][1]
        if i + 1 not in col_x:
            return left + 8 + 7 * gap_used[i]
        right = col_x[i + 1][0]
        return left + (right - left) * gap_used[i] / (gap_runs[i] + 1)

    routes: dict[int, list] = {}
    long_i = back_i = 0
    for e in edges:
        f, t, idx = e["f"], e["t"], e["idx"]
        if e in fwd:
            p0, p1 = slot(f, "R", idx), slot(t, "L", idx)
            if e in longs:
                y_ch = TOP - 16 - 12 * long_i
                long_i += 1
                xa, xb = gap_x(ci[f]), gap_x(ci[t] - 1)
                routes[idx] = [p0, (xa, p0[1]), (xa, y_ch), (xb, y_ch), (xb, p1[1]), p1]
            else:
                xm = gap_x(ci[f])
                routes[idx] = [p0, (xm, p0[1]), (xm, p1[1]), p1]
        else:  # return link: out to the right gap, down to its own lane, back, up the gap left of the target
            p0, p1 = slot(f, "R", idx), slot(t, "L", idx)
            yb = floor_y + 18 * back_i
            back_i += 1
            xa, xb = gap_x(ci[f]), gap_x(ci[t] - 1)
            routes[idx] = [p0, (xa, p0[1]), (xa, yb), (xb, yb), (xb, p1[1]), p1]

    hot_e = edge_of.get(hl_edge) if hl_edge is not None else None
    for e in edges:
        hot = e["idx"] == hot_e
        color = ORANGE if e["ctrl"] else BLUE
        sc.line(routes[e["idx"]], HILITE if hot else color, 4 if hot else (1.8 if e["ctrl"] else 2.2),
                dash=None if hot or not e["ctrl"] else "6 4", arrow=True)

    for n, (x0, y0, w, h) in pos.items():
        hot = n in hl_nodes
        if n in internal:
            sc.rect(x0 + 3, y0 + 3, w, h, fill="#e3e8ef", rx=9)
            sc.rect(x0, y0, w, h, fill=tint(HILITE, 0.72) if hot else WHITE, stroke=HILITE if hot else BLUE, sw=3.5 if hot else 2, rx=9)
            sc.text(x0 + w / 2, y0 + 24, n, 13.5, INK, "middle", bold=True)
            yy = y0 + 40
            for ln in _wrap(desc.get(n, ""), w - 20, 10.5):
                sc.text(x0 + w / 2, yy, ln, 10.5, MUTED, "middle")
                yy += 14
            pins = ports.get(n.lower(), [])
            if pins:
                sc.line([(x0 + 10, yy - 4), (x0 + w - 10, yy - 4)], GRID, 1)
                yy += 8
                for pn in pins[:5]:
                    wl = _width_label(pn.get("w"))
                    arrow = "\u2192" if pn.get("dir") == "IN" else "\u2190" if pn.get("dir") == "OUT" else "\u2194"
                    txt = f"{arrow} {pn['n']}" + (f" [{wl}]" if wl else "")
                    sc.text(x0 + 12, yy, _fit(txt, w - 24, 10, mono=True), 10, colors.get(pn.get("g"), INK), mono=True)
                    yy += 13
                if len(pins) > 5:
                    sc.text(x0 + w - 12, yy - 13, f"+{len(pins) - 5}", 9.5, MUTED, "end")
        else:
            sc.rect(x0, y0, w, h, fill=tint(HILITE, 0.72) if hot else "#f3f4f6", stroke=HILITE if hot else MUTED,
                    sw=2.5 if hot else 1.4, rx=22, dash=None if hot else "4 3")
            sc.text(x0 + w / 2, y0 + h / 2 + 4, _fit(n, w - 16, 12.5), 12.5, INK, "middle", italic=True)

    # labels / badges: only where they cover no box and no other label
    placed: list[tuple] = []
    legend: list[tuple] = []
    n_badge = 0
    for e in edges:
        if not e["labels"]:
            continue
        hot = e["idx"] == hot_e
        color = HILITE if hot else (ORANGE if e["ctrl"] else BLUE)
        pts = routes[e["idx"]]
        text = _fit(", ".join(e["labels"]), 170, 10)
        spot = None
        if not badges:
            tw = text_w(text, 10) + 8
            for frac in (0.5, 0.4, 0.6, 0.3, 0.7, 0.2, 0.8, 0.1, 0.9):
                px, py = along(pts, frac)
                box = (px - tw / 2, py - 9, px + tw / 2, py + 9)
                if not _overlaps(box, node_boxes + placed):
                    spot = (px, py)
                    placed.append(box)
                    sc.label(px, py, text, 10, color)
                    break
        if spot is None:  # badge
            n_badge += 1
            num = str(n_badge)
            for frac in (0.5, 0.4, 0.6, 0.3, 0.7, 0.2, 0.8, 0.1, 0.9, 0.05, 0.95):
                px, py = along(pts, frac)
                box = (px - 10, py - 10, px + 10, py + 10)
                if not _overlaps(box, node_boxes + placed, 1):
                    break
            placed.append(box)
            sc.circle(px, py, 9, WHITE, color, 1.8)
            sc.text(px, py + 3.6, num, 10, color, "middle", bold=True)
            legend.append((num, f"{e['f']} \u2192 {e['t']}: " + ", ".join(e["labels"]), color))

    if hot_e is not None and dot is not None:
        tx, ty = along(routes[hot_e], dot)
        sc.circle(tx, ty, 8, HILITE, WHITE, 2.5)

    ly = floor_y + 18 * len(backs) + 26
    sc.line([(M, ly), (M + 34, ly)], BLUE, 2.2, arrow=True)
    sc.text(M + 42, ly + 4, "data", 10.5, MUTED)
    sc.line([(M + 90, ly), (M + 124, ly)], ORANGE, 1.8, dash="6 4", arrow=True)
    sc.text(M + 132, ly + 4, "control", 10.5, MUTED)
    sc.rect(M + 196, ly - 7, 22, 14, fill="#f3f4f6", stroke=MUTED, rx=7, dash="4 3")
    sc.text(M + 224, ly + 4, "outside the design", 10.5, MUTED)
    if legend:
        colw = (sc.w - 2 * M) / 2
        for k, (num, txt, color) in enumerate(legend):
            lx = M + (k % 2) * colw
            yy = ly + 28 + (k // 2) * 18
            sc.circle(lx + 8, yy - 4, 8, WHITE, color, 1.5)
            sc.text(lx + 8, yy - 0.5, num, 9.5, color, "middle", bold=True)
            sc.text(lx + 22, yy, _fit(txt, colw - 30, 10.5), 10.5, INK)
    _caption(sc, caption)
    sc.meta = {"routes": routes, "boxes": pos, "badges": len(legend), "edges": edges}  # used by tests
    return sc


def flow_path(blocks: list[dict], links: list[dict], flow: list[str] | None = None) -> list[int]:
    """Indices of links forming the main transaction path (model 'flow' if given, else follow data links)."""
    if flow and len(flow) >= 2:
        idx = []
        for a, b in zip(flow, flow[1:]):
            i = next((i for i, l in enumerate(links) if l["f"].lower() == a.lower() and l["t"].lower() == b.lower()), None)
            if i is not None:
                idx.append(i)
        if idx:
            return idx
    internal = {b["n"].lower() for b in blocks}
    starts = [i for i, l in enumerate(links) if l["f"].lower() not in internal and l.get("k") != "ctrl"] or list(range(len(links)))[:1]
    if not starts:
        return []
    path, seen = [starts[0]], {starts[0]}
    while len(path) < 12:
        cur = links[path[-1]]["t"].lower()
        nxt = next((i for i, l in enumerate(links) if l["f"].lower() == cur and i not in seen and l.get("k") != "ctrl"), None)
        if nxt is None:
            nxt = next((i for i, l in enumerate(links) if l["f"].lower() == cur and i not in seen), None)
        if nxt is None:
            break
        path.append(nxt)
        seen.add(nxt)
    return path


# ---------------------------------------------------------------------------
# State machine
# ---------------------------------------------------------------------------
def is_error_state(st: dict) -> bool:
    return bool(ERROR_RX.search(st["n"]) or ERROR_RX.search(st.get("d", "") or "") and "error" in (st.get("d", "") or "").lower())


def _sub(f: dict, name: str, trs: list[dict], path: list[str] | None = None) -> dict:
    used = {x for t in trs for x in (t["f"], t["t"])}
    return {**f, "name": name, "tr": trs, "path": path or [], "states": [s for s in f["states"] if s["n"] in used],
            "reset": f.get("reset") if f.get("reset") in used else ""}


def event_of(cond: str) -> str:
    """The event a transition condition starts with: "trap not delegated ..." -> "trap", "SRET with V=0" -> "SRET"."""
    w = re.sub(r"^\W*(?:(?:when|if|on|after|the|a|an)\s+)*", "", cond or "", flags=re.I).split()
    return w[0].strip(",;:()") if w else ""


def split_fsm(f: dict, max_edges: int = 8) -> list[dict]:
    """A dense FSM as several small figures: one per event (first word of the condition: trap, SRET, ...);
    a crowded event is split again by its shared target ("trap into M-mode") or source ("SRET from HS-mode")."""
    if len(f["tr"]) <= max_edges:
        return [f]
    ev: dict[str, list] = defaultdict(list)
    for t in f["tr"]:
        ev[(event_of(t.get("c")) or "other").lower()].append(t)
    small = [k for k, v in ev.items() if len(v) < 2]
    if len(small) > 1:
        ev["other"] = [t for k in small for t in ev.pop(k)] + ev.get("other", [])
    out = []
    for k, trs in ev.items():
        label = event_of(trs[0].get("c")) if k != "other" else "other events"
        if len(trs) <= 6:
            out.append(_sub(f, f"{f.get('name') or 'FSM'}: {label}", trs))
            continue
        end = "t" if len({t["t"] for t in trs}) <= len({t["f"] for t in trs}) else "f"
        for x in dict.fromkeys(t[end] for t in trs):
            out.append(_sub(f, f"{f.get('name') or 'FSM'}: {label} {'into' if end == 't' else 'from'} {x}",
                            [t for t in trs if t[end] == x]))
    return out


def path_only(f: dict) -> dict:
    """Only the golden path's states and moves: the walkthrough animation without the other transitions."""
    p = f.get("path") or []
    trs = [t for t in f["tr"] if (t["f"], t["t"]) in set(zip(p, p[1:]))]
    return _sub(f, f.get("name") or "FSM", trs, p) if trs else f


def fsm(f: dict, hl_state: str | None = None, hl_edge: int | None = None, dot: float | None = None,
        caption: str = "", cite: str = "") -> Scene:
    states = [s["n"] for s in f["states"]]
    sd = {s["n"]: s for s in f["states"]}
    # No reset state stated: lay out from where the golden path starts, else from a state that leads somewhere
    # (starting at a dead end, e.g. "nonexistent", stacks every state in one column).
    path = [p for p in f.get("path") or [] if p in sd]
    start = f.get("reset") if f.get("reset") in sd else path[0] if path else \
        next((s for s in states if any(t["f"] == s for t in f["tr"])), states[0])
    # Columns follow the golden path; with no path, breadth-first from the start (a start that reaches every
    # state in one step, e.g. privilege modes, would otherwise stack them all in one column).
    roots = [s for s in states if any(t["f"] == s for t in f["tr"]) and not any(t["t"] == s != t["f"] for t in f["tr"])]
    lay = ({st: i for i, st in enumerate(dict.fromkeys(path))} if len(set(path)) >= 3 else
           {r: 0 for r in roots} if roots and not path and start != f.get("reset") else {start: 0})
    q = list(lay)
    while q:
        cur = q.pop(0)
        for t in f["tr"]:
            if t["f"] == cur and t["t"] not in lay:
                lay[t["t"]] = lay[cur] + 1
                q.append(t["t"])
    mx = max(lay.values(), default=0)
    for s in states:
        lay.setdefault(s, mx + 1)
    cols: dict[int, list[str]] = defaultdict(list)
    for s in states:
        cols[lay[s]].append(s)
    W_ = {s: max(116, text_w(s, 13, True) + 34) for s in states}
    skip = max((lay[t["t"]] - lay[t["f"]] - 1 for t in f["tr"] if lay.get(t["t"], 0) > lay.get(t["f"], 0) + 1), default=0)
    NH, GAPX, GAPY, M, TOP = 46, 120 if skip == 0 and len(cols) > 6 else 200, 58, 70, 92 + 28 * skip  # room for labels
    col_w = {k: max(W_[s] for s in cols[k]) for k in cols}
    rows = max(len(v) for v in cols.values())
    pos, x = {}, M
    for k in sorted(cols):
        ys = TOP + (rows - len(cols[k])) * (NH + GAPY) / 2
        for i, s in enumerate(cols[k]):
            pos[s] = (x + (col_w[k] - W_[s]) / 2, ys + i * (NH + GAPY), W_[s], NH)
        x += col_w[k] + GAPX
    base = TOP + rows * (NH + GAPY) - GAPY
    path_pairs = set(zip(f.get("path") or [], (f.get("path") or [])[1:]))
    n_back = sum(1 for t in f["tr"] if t["f"] != t["t"] and lay.get(t["t"], 0) <= lay.get(t["f"], 0))
    H = base + 40 + 30 * n_back + 46 + (40 if caption else 0)
    sc = Scene(max(x - GAPX + M, 560), H)
    sc.text(24, 32, f.get("name") or "State machine", 17, INK, bold=True)
    sc.text(24, 50, (f"reset state: {f['reset']}" if f.get("reset") else "reset state: not stated") + (f"   ·   {cite}" if cite else ""), 11, MUTED)

    pair_n: dict[tuple, int] = defaultdict(int)
    back_i = 0
    labels = []
    edge_pts = {}
    for i, t in enumerate(f["tr"]):
        a, b = t["f"], t["t"]
        if a not in pos or b not in pos:
            continue
        ax, ay, aw, ah = pos[a]
        bx, by, bw, bh = pos[b]
        k = pair_n[(a, b)]
        pair_n[(a, b)] += 1
        if a == b:
            p0, p1 = (ax + aw * 0.3, ay), (ax + aw * 0.7, ay)
            pts = quad(p0, (ax + aw / 2, ay - 62 - 14 * k), p1)
            lab = (ax + aw / 2, ay - 40 - 14 * k)
        elif lay[b] > lay[a]:
            p0, p1 = (ax + aw, ay + ah / 2 + 6 * k), (bx, by + bh / 2 + 6 * k)
            c = ((p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2 - 18 * k - 56 * (lay[b] - lay[a] - 1))  # arc over skipped columns
            pts = quad(p0, c, p1)
            # fan-in/fan-out: put the label at the spread-out end, not where the edges converge
            n_out, n_in = sum(x["f"] == a for x in f["tr"]), sum(x["t"] == b for x in f["tr"])
            lab = along(pts, 0.5 if n_out == n_in or lay[b] - lay[a] > 1 else 0.3 if n_in > n_out else 0.7)
        else:
            yb = base + 34 + 30 * back_i
            back_i += 1
            p0, p1 = (ax + aw / 2 + 8, ay + ah), (bx + bw / 2 - 8, by + bh)
            pts = quad(p0, ((p0[0] + p1[0]) / 2, 2 * yb - (p0[1] + p1[1]) / 2), p1)
            lab = along(pts, 0.5)
        edge_pts[i] = pts
        err = is_error_state(sd[b]) and not is_error_state(sd[a])
        on_path = (a, b) in path_pairs
        hot = hl_edge == i
        color = HILITE if hot else RED if err else INK if on_path else "#8a94a3"
        sc.line(pts, color, 4 if hot else 2.4 if on_path else 1.5, dash="6 4" if err and not hot else None, arrow=True)
        if t.get("c"):
            labels.append((lab, _fit(t["c"], 170, 10), color))
    for (lx, ly), s, c in labels:
        sc.label(lx, ly, s, 10, c)
    if hl_edge is not None and dot is not None and hl_edge in edge_pts:
        px, py = along(edge_pts[hl_edge], dot)
        sc.circle(px, py, 8, HILITE, WHITE, 2.5)

    for s, (x0, y0, w, h) in pos.items():
        st = sd[s]
        if s == hl_state:
            fill, stroke, sw = tint(HILITE, 0.55), HILITE, 3.5
        elif s == f.get("reset"):
            fill, stroke, sw = tint(GREEN, 0.82), GREEN, 2.2
        elif is_error_state(st):
            fill, stroke, sw = tint(RED, 0.85), RED, 2.2
        else:
            fill, stroke, sw = tint(BLUE, 0.88), BLUE, 2
        sc.rect(x0 + 3, y0 + 3, w, h, fill="#e3e8ef", rx=h / 2)
        sc.rect(x0, y0, w, h, fill=fill, stroke=stroke, sw=sw, rx=h / 2, title=st.get("d", ""))
        sc.text(x0 + w / 2, y0 + h / 2 + 5, s, 13, INK, "middle", bold=True)
    if f.get("reset") in pos:
        x0, y0, w, h = pos[f["reset"]]
        sc.circle(x0 - 44, y0 + h / 2, 6, INK)
        sc.line([(x0 - 38, y0 + h / 2), (x0 - 2, y0 + h / 2)], INK, 1.8, arrow=True)
        sc.text(x0 - 44, y0 + h / 2 - 12, "reset", 10, MUTED, "middle")
    ly = H - (40 if caption else 0) - 20
    items = [(tint(GREEN, 0.82), GREEN, "reset state"), (tint(BLUE, 0.88), BLUE, "state"), (tint(RED, 0.85), RED, "error state")]
    lx = 24
    for fill, stroke, name in items:
        sc.rect(lx, ly - 10, 26, 14, fill=fill, stroke=stroke, sw=1.5, rx=7)
        sc.text(lx + 32, ly + 1, name, 10.5, MUTED)
        lx += 40 + text_w(name, 10.5)
    sc.line([(lx, ly - 3), (lx + 30, ly - 3)], INK, 2.4, arrow=True)
    sc.text(lx + 36, ly + 1, "golden path", 10.5, MUTED)
    lx += 110
    sc.line([(lx, ly - 3), (lx + 30, ly - 3)], RED, 1.5, dash="6 4", arrow=True)
    sc.text(lx + 36, ly + 1, "into error", 10.5, MUTED)
    _caption(sc, caption)
    return sc


# ---------------------------------------------------------------------------
# Timing
# ---------------------------------------------------------------------------
def expand(wd: dict) -> list[list[tuple]]:
    """Per signal, per cycle: ('clk',) ('0',) ('1',) ('x',) ('z',) or ('d', label, segment_id)."""
    out = []
    for s in wd["signal"]:
        vals, prev, di, seg = [], None, 0, -1
        data = s.get("data", [])
        for ch in s["wave"]:
            if ch == ".":
                vals.append(prev if prev else ("x",))
                continue
            if ch in "pPnN":
                prev = ("clk",)
            elif ch in "1hH":
                prev = ("1",)
            elif ch in "0lL":
                prev = ("0",)
            elif ch in "zZ":
                prev = ("z",)
            elif ch in "=23456789":
                seg += 1
                prev = ("d", data[di] if di < len(data) else "", seg)
                di += 1
            else:
                prev = ("x",)
            vals.append(prev)
        out.append(vals)
    return out


def transfers(wd: dict) -> dict[int, str]:
    """Cycles where a valid/ready (or req/ack) pair is high together -> description."""
    names = [s["name"] for s in wd["signal"]]
    vals = expand(wd)
    pairs = []
    for i, n in enumerate(names):
        m = re.match(r"(.*?)(valid|vld|req)$", n, re.I)
        if m:
            other = {"valid": "ready", "vld": "rdy", "req": "ack"}[m.group(2).lower()]
            j = next((j for j, o in enumerate(names) if re.fullmatch(re.escape(m.group(1)) + other, o, re.I)), None)
            if j is not None:
                pairs.append((i, j, m.group(1)))
    out: dict[int, str] = {}
    n = len(vals[0]) if vals else 0
    for i, j, prefix in pairs:
        bus = next((k for k, nm in enumerate(names) if nm.lower().startswith(prefix.lower()) and any(v[0] == "d" for v in vals[k])), None)
        for c in range(n):
            if vals[i][c] == ("1",) and vals[j][c] == ("1",):
                what = f"{names[i]} & {names[j]} high"
                if bus is not None and vals[bus][c][0] == "d":
                    what += f": {vals[bus][c][1] or 'data'} transferred"
                out[c] = what
    return out


def timing_notes(wd: dict) -> list[str]:
    names = [s["name"] for s in wd["signal"]]
    vals = expand(wd)
    xf = transfers(wd)
    n = len(vals[0]) if vals else 0
    notes = []
    for c in range(n):
        ev = []
        for k, nm in enumerate(names):
            v, pv = vals[k][c], (vals[k][c - 1] if c else None)
            if v[0] == "clk":
                continue
            if v != pv:
                if v == ("1",):
                    ev.append(f"{nm} ↑")
                elif v == ("0",) and pv is not None:
                    ev.append(f"{nm} ↓")
                elif v[0] == "d" and (pv is None or pv[0] != "d" or pv[2] != v[2]):
                    ev.append(f"{nm} = {v[1]}" if v[1] else f"{nm} changes")
                elif v == ("x",) and pv is not None:
                    ev.append(f"{nm} don't care")
        if c in xf:
            ev.append("TRANSFER: " + xf[c])
        notes.append(f"cycle {c}: " + ("; ".join(ev) if ev else "no change"))
    return notes


def timing(wd: dict, cursor: int | None = None, caption: str = "", colors: dict | None = None) -> Scene:
    names = [s["name"] for s in wd["signal"]]
    vals = expand(wd)
    n = len(vals[0]) if vals else 1
    xf = transfers(wd)
    NAMEW = max([text_w(s, 12, mono=True) for s in names] + [80]) + 30
    CW, LH, TOP = 54, 38, 92
    sc = Scene(NAMEW + n * CW + 30, TOP + len(names) * LH + 34 + (40 if caption else 0))
    sc.text(20, 30, wd.get("head", {}).get("text", "") or "Timing", 16, INK, bold=True)
    sc.text(20, 48, "green columns: a transfer happens (valid/ready or req/ack both high)", 10.5, MUTED)
    x0 = NAMEW
    for c in range(n):
        if c in xf:
            sc.rect(x0 + c * CW, TOP - 12, CW, len(names) * LH + 12, fill=tint(GREEN, 0.86))
            cx = x0 + c * CW + CW / 2
            sc.line([(cx - 6, TOP - 22), (cx - 1, TOP - 16), (cx + 7, TOP - 28)], GREEN, 2.4)
    if cursor is not None:
        sc.rect(x0 + cursor * CW, TOP - 12, CW, len(names) * LH + 12, fill=tint(HILITE, 0.7))
    for c in range(n + 1):
        sc.line([(x0 + c * CW, TOP - 8), (x0 + c * CW, TOP + len(names) * LH)], GRID, 1)
    for c in range(n):
        sc.text(x0 + c * CW + CW / 2, TOP + len(names) * LH + 16, str(c), 10, MUTED, "middle")
    if cursor is not None:
        cx = x0 + cursor * CW + CW / 2
        sc.poly([(cx - 7, TOP - 30), (cx + 7, TOP - 30), (cx, TOP - 20)], HILITE)
    for r, nm in enumerate(names):
        y0 = TOP + r * LH
        hi, lo = y0 + 8, y0 + LH - 10
        mid = (hi + lo) / 2
        if r % 2:
            sc.rect(0, y0, NAMEW - 6, LH, fill=PANEL)
        is_clk = any(v[0] == "clk" for v in vals[r])
        color = "#5b6675" if is_clk else (colors or {}).get(nm, BLUE)
        sc.text(14, mid + 4, nm, 12, INK, mono=True)
        prev = None
        row_labels = []
        for c, v in enumerate(vals[r]):
            xa, xb = x0 + c * CW, x0 + (c + 1) * CW
            if v[0] == "clk":
                sc.line([(xa, lo), (xa, hi), (xa + CW / 2, hi), (xa + CW / 2, lo), (xb, lo)], color, 1.6)
            elif v[0] in "01":
                y = hi if v[0] == "1" else lo
                if prev and prev[0] in "01" and prev != v:
                    sc.line([(xa, lo), (xa, hi)], color, 2)
                elif prev and prev[0] not in "01":
                    sc.line([(xa, mid), (xa + 4, y)], color, 2)
                sc.line([(xa + (4 if prev and prev[0] not in '01' else 0), y), (xb, y)], color, 2.2)
            elif v[0] == "z":
                sc.line([(xa, mid), (xb, mid)], PURPLE, 1.8)
            elif v[0] == "x":
                sc.rect(xa, hi, CW, lo - hi, fill="#eef0f3")
                for k in range(0, CW, 8):
                    sc.line([(xa + k, lo), (min(xa + k + 8, xb), hi)], "#b8bec8", 1)
            elif v[0] == "d":
                start = prev is None or prev[0] != "d" or prev[2] != v[2]
                end = c + 1 >= n or vals[r][c + 1][0] != "d" or vals[r][c + 1][2] != v[2]
                pts = [(xa + (5 if start else 0), hi), (xb - (5 if end else 0), hi)]
                pts += [(xb, mid)] if end else [(xb, hi), (xb, lo)]
                pts += [(xb - (5 if end else 0), lo), (xa + (5 if start else 0), lo)]
                pts += [(xa, mid)] if start else [(xa, lo), (xa, hi)]
                sc.poly(pts, tint(color, 0.8))
                sc.line([(xa + (5 if start else 0), hi), (xb - (5 if end else 0), hi)], color, 1.6)
                sc.line([(xa + (5 if start else 0), lo), (xb - (5 if end else 0), lo)], color, 1.6)
                if start:
                    sc.line([(xa + 5, hi), (xa, mid), (xa + 5, lo)], color, 1.6)
                    run = 1
                    while c + run < n and vals[r][c + run][0] == "d" and vals[r][c + run][2] == v[2]:
                        run += 1
                    row_labels.append((xa + run * CW / 2, mid + 4, _fit(v[1], run * CW - 12, 10.5, True)))
                if end:
                    sc.line([(xb - 5, hi), (xb, mid), (xb - 5, lo)], color, 1.6)
            prev = v
        for lx, ly, txt in row_labels:
            sc.text(lx, ly, txt, 10.5, INK, "middle", bold=True)
    _caption(sc, caption)
    return sc


# ---------------------------------------------------------------------------
# Register bitfields
# ---------------------------------------------------------------------------
ACCESS_COLORS = [(r"^(rw|r/w|wr)$", BLUE, "read/write"), (r"^(ro|r)$", "#7b8794", "read-only"),
                 (r"^(w1c|w1s|rc|rs|wc|rw1c|w0c)$", ORANGE, "write-1 / read side effect"),
                 (r"^(wo|w)$", PURPLE, "write-only")]


def _acc_color(acc: str, name: str):
    if RESERVED.match(name or "") or re.match(r"^(rsvd|reserved)$", acc or "", re.I):
        return None, "reserved"
    for rx, c, lab in ACCESS_COLORS:
        if re.match(rx, (acc or "").strip(), re.I):
            return c, lab
    return TEAL, "other/unspecified"


def register(reg: dict) -> Scene:
    fields = [f for f in reg.get("fields") or [] if f["msb"] is not None]
    top_bit = max([f["msb"] for f in fields] + [7])
    hexd = re.sub(r"[^0-9a-f]", "", str(reg.get("rst", "")).lower().removeprefix("0x").split("'h")[-1])
    if str(reg.get("rst", "")).lower().startswith(("0x", "32'h", "64'h", "16'h")) and hexd:
        top_bit = max(top_bit, len(hexd) * 4 - 1)
    width = next(w for w in (8, 16, 32, 64, 128) if top_bit < w)
    per_row = min(16, width)
    rows = width // per_row
    CW, CH, M, TOP = 38, 46, 24, 72
    sc = Scene(M * 2 + per_row * CW, TOP + rows * (CH + 44) + 40)
    head = reg["n"] + (f"  @ {reg['off']}" if reg.get("off") else "") + (f"   reset {reg['rst']}" if reg.get("rst") else "")
    sc.text(M, 30, head, 16, INK, bold=True)
    if reg.get("d"):
        sc.text(M, 48, _fit(reg["d"], sc.w - 2 * M, 11), 11, MUTED)
    owner = {}
    for f in fields:
        for b in range(f["lsb"], f["msb"] + 1):
            owner[b] = f
    used = set()
    for r in range(rows):
        hi_bit = width - 1 - r * per_row
        y = TOP + r * (CH + 44)
        for i in range(per_row):
            b = hi_bit - i
            sc.text(M + i * CW + CW / 2, y - 6, str(b), 9.5, MUTED, "middle")
        i = 0
        while i < per_row:
            b = hi_bit - i
            f = owner.get(b)
            j = i
            while j + 1 < per_row and owner.get(hi_bit - j - 1) is f:
                j += 1
            x, w = M + i * CW, (j - i + 1) * CW
            if f is None:
                sc.rect(x, y, w, CH, fill="#f6f7f9", stroke="#c9ced6", sw=1)
                for k in range(0, int(w), 9):
                    sc.line([(x + k, y + CH), (min(x + k + CH, x + w), y + max(0, CH - (x + w - x - k)))], "#dde1e6", 1)
            else:
                c, lab = _acc_color(f.get("acc", ""), f.get("n", ""))
                used.add(lab)
                if c is None:
                    sc.rect(x, y, w, CH, fill="#eceef1", stroke="#9aa3ae", sw=1.2)
                    for k in range(0, int(w), 8):
                        sc.line([(x + k, y + CH), (x + k + 8, y)], "#cfd4da", 1)
                else:
                    sc.rect(x, y, w, CH, fill=tint(c, 0.78), stroke=c, sw=1.6)
                nm = f.get("n", "")  # one-bit fields: shrink the name (down to 8 pt) before cutting it
                sz = next((z for z in (11.5, 10, 9, 8) if text_w(nm, z, True) <= w - 4), 8)
                sc.text(x + w / 2, y + CH / 2 + 2, _fit(nm, w - 4, sz, True), sz, INK, "middle", bold=True)
                if f.get("acc"):
                    sc.text(x + w / 2, y + CH - 7, _fit(f["acc"], w - 6, 9), 9, MUTED, "middle")
                if f.get("rst") not in (None, "") and f["lsb"] == hi_bit - j:
                    rs = f"reset {f['rst']}" if text_w(f"reset {f['rst']}", 9.5) <= w - 4 else f"={f['rst']}"
                    sc.text(x + w / 2, y + CH + 15, _fit(rs, w - 2, 9.5), 9.5, MUTED, "middle")
            i = j + 1
    lx, ly = M, sc.h - 14
    for rx, c, lab in ACCESS_COLORS + [(None, None, "reserved")]:
        if lab in used:
            sc.rect(lx, ly - 10, 16, 12, fill=tint(c, 0.78) if c else "#eceef1", stroke=c or "#9aa3ae", sw=1.2)
            sc.text(lx + 22, ly, lab, 10.5, MUTED)
            lx += 34 + text_w(lab, 10.5)
    return sc


# ---------------------------------------------------------------------------
# Dependency graph
# ---------------------------------------------------------------------------
REL_COLORS = {"sets": GREEN, "asserts": GREEN, "causes": BLUE, "triggers": BLUE, "transition": BLUE,
              "clears": RED, "deasserts": RED, "resets": RED, "disables": RED,
              "enables": ORANGE, "gates": ORANGE, "requires": ORANGE, "depends_on": ORANGE,
              "blocks": "#7b8794", "stalls": "#7b8794", "overrides": PURPLE, "priority": PURPLE,
              "precedes": TEAL, "timing": TEAL, "related": "#a0a8b3"}
KIND_COL = {"input": 0, "control": 1, "state": 2, "event": 2, "error": 2, "other": 2, "status": 3, "output": 4}
KIND_STYLE = {"input": BLUE, "output": GREEN, "control": PURPLE, "status": ORANGE, "error": RED, "state": TEAL,
              "event": "#5b6675", "other": "#5b6675"}
KIND_NAME = {"input": "input signal", "output": "output signal", "control": "control field", "status": "status field",
             "error": "error", "state": "FSM state", "event": "event", "other": "other"}


def split_graph(edges: list[dict], max_edges: int = 12) -> list[tuple[str, list[dict]]]:
    """A busy dependency graph as several small ones: (hub, edges) per connected part. A big part is peeled
    hub by hub (the busiest node and all its edges); parts of 1-2 edges are packed into shared "" groups."""
    if len(edges) <= max_edges:
        return [("", edges)]
    parent: dict[str, str] = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            x = parent[x]
        return x
    for e in edges:
        parent[find(e["a"])] = find(e["b"])
    parts: dict[str, list] = defaultdict(list)
    for e in edges:
        parts[find(e["a"])].append(e)

    def hub(es):
        deg: dict[str, int] = defaultdict(int)
        for e in es:
            deg[e["a"]] += 1
            deg[e["b"]] += 1
        return max(deg, key=deg.get)
    out, small = [], []
    for es in sorted(parts.values(), key=len, reverse=True):
        while len(es) > max_edges:
            h = hub(es)
            out.append((h, [e for e in es if h in (e["a"], e["b"])]))
            es = [e for e in es if h not in (e["a"], e["b"])]
        if len(es) <= 2:
            small += es
        elif es:
            out.append((hub(es), es))
    out += [("", small[i:i + max_edges]) for i in range(0, len(small), max_edges)]
    return out


def dependencies(nodes: list[dict], edges: list[dict], title: str = "Dependencies") -> Scene:
    deg: dict[str, int] = defaultdict(int)
    for e in edges:
        deg[e["a"]] += 1
        deg[e["b"]] += 1
    nodes = [n for n in nodes if deg[n["id"]]]
    if len(nodes) > 36:
        keep = {n["id"] for n in sorted(nodes, key=lambda n: -deg[n["id"]])[:36]}
        nodes = [n for n in nodes if n["id"] in keep]
        edges = [e for e in edges if e["a"] in keep and e["b"] in keep]
    # Columns by cause -> effect: each node one column right of what drives it (longest path; a cycle stops
    # at the node count). Kind columns stacked same-kind chains (an event setting events) into one column.
    ids = {n["id"] for n in nodes}
    lay = {i: 0 for i in ids}
    for _ in range(len(ids)):
        moved = False
        for e in edges:
            if e["a"] in ids and e["b"] in ids and e["a"] != e["b"] and lay[e["a"]] + 1 > lay[e["b"]] and lay[e["a"]] + 1 < len(ids):
                lay[e["b"]], moved = lay[e["a"]] + 1, True
        if not moved:
            break
    cols: dict[int, list[dict]] = defaultdict(list)
    for n in nodes:
        cols[lay[n["id"]]].append(n)
    NH, GAPY, GAPX, M = 30, 16, 150, 30
    widths = {n["id"]: min(300, max(96, text_w(n["label"], 11.5, True, True) + 26)) for n in nodes}  # full name in the table
    used_cols = sorted(cols)
    col_of = {n["id"]: used_cols.index(k) for k in used_cols for n in cols[k]}
    spans = [abs(col_of[e["a"]] - col_of[e["b"]]) for e in edges if e["a"] in col_of and e["b"] in col_of]
    n_long = sum(1 for sp in spans if sp >= 2)
    TOP = 76 + (34 + 12 * min(n_long, 6) if n_long else 0)
    nbrs: dict[str, list[str]] = defaultdict(list)
    for e in edges:
        nbrs[e["a"]].append(e["b"])
        nbrs[e["b"]].append(e["a"])
    for _ in range(3):  # barycentre ordering: fewer crossings
        for k in used_cols:  # ranks refreshed per column, or two columns keep swapping instead of settling
            rank = {n["id"]: i for c in used_cols for i, n in enumerate(cols[c])}
            cols[k].sort(key=lambda n: (sum(rank[x] for x in nbrs[n["id"]] if x in rank) / max(1, len([x for x in nbrs[n["id"]] if x in rank]))))
    col_w = {k: max(widths[n["id"]] for n in cols[k]) for k in used_cols}
    rows = max((len(v) for v in cols.values()), default=1)
    pos, x = {}, M
    for k in used_cols:
        ys = TOP + (rows - len(cols[k])) * (NH + GAPY) / 2
        for i, n in enumerate(cols[k]):
            pos[n["id"]] = (x + (col_w[k] - widths[n["id"]]) / 2, ys + i * (NH + GAPY), widths[n["id"]], NH)
        x += col_w[k] + GAPX
    H = TOP + rows * (NH + GAPY) + 70
    legend_kinds = [k for k in ("input", "control", "state", "event", "error", "status", "output") if any(n["kind"] == k for n in nodes)]
    legend_w = 2 * M + sum(34 + text_w(KIND_NAME[k], 10.5) for k in legend_kinds) + 56 + text_w("inferred from co-mention (check)", 10.5)
    sc = Scene(max(x - GAPX + M, 640, legend_w), H)
    sc.text(M, 30, title, 17, INK, bold=True)
    sc.text(M, 48, "left to right: cause → effect; box colour = kind (see legend)", 10.5, MUTED)
    labels = []
    pair_n: dict[tuple, int] = defaultdict(int)
    for e in edges:
        if e["a"] not in pos or e["b"] not in pos or e["a"] == e["b"]:
            continue
        ax, ay, aw, ah = pos[e["a"]]
        bx, by, bw, bh = pos[e["b"]]
        k = pair_n[(e["a"], e["b"])]
        pair_n[(e["a"], e["b"])] += 1
        color = REL_COLORS.get(e["rel"], "#a0a8b3")
        span = abs(col_of.get(e["a"], 0) - col_of.get(e["b"], 0))
        if bx > ax and span >= 2:  # jump over the columns in between
            p0, p1 = (ax + aw, ay + ah / 2), (bx, by + bh / 2)
            long_i = sum(1 for _ in labels)
            peak = TOP - 16 - 12 * (long_i % 6)
            c = ((p0[0] + p1[0]) / 2, (4 * peak - p0[1] - p1[1]) / 2)
        elif bx > ax:
            p0, p1 = (ax + aw, ay + ah / 2), (bx, by + bh / 2)
            c = ((p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2 - 10 - 16 * k)
        elif bx < ax:
            p0, p1 = (ax, ay + ah / 2), (bx + bw, by + bh / 2)
            c = ((p0[0] + p1[0]) / 2, max(p0[1], p1[1]) + 60 + 16 * k)
        else:  # same column: loop out to the right, wide enough to carry a label
            p0, p1 = (ax + aw, ay + ah / 2), (bx + bw, by + bh / 2)
            c = (ax + aw + 90 + 16 * k, (p0[1] + p1[1]) / 2)
        pts = quad(p0, c, p1)
        weak = e.get("conf") == "low"
        sc.line(pts, color, 1.3 if weak else 2, dash="4 4" if weak else None, arrow=True)
        lab = e["rel"].replace("_", " ") + (f" +{e['cyc']}cyc" if e.get("cyc") else "")
        labels.append((along(pts, 0.5), lab, color))
    for n in nodes:
        x0, y0, w, h = pos[n["id"]]
        c = KIND_STYLE.get(n["kind"], "#5b6675")
        sc.rect(x0, y0, w, h, fill=tint(c, 0.86), stroke=c, sw=1.8, rx=6, title=n.get("title", ""))
        sc.text(x0 + w / 2, y0 + h / 2 + 4, _fit(n["label"], w - 10, 11.5, True, True), 11.5, INK, "middle", bold=True, mono=True)
    for (lx, ly), txt, c in labels:  # last, so boxes never hide them
        sc.label(lx, ly, txt, 9.5, c)
    lx, ly = M, H - 18
    for kind in legend_kinds:
        c = KIND_STYLE[kind]
        sc.rect(lx, ly - 10, 16, 12, fill=tint(c, 0.86), stroke=c, rx=3)
        sc.text(lx + 22, ly, KIND_NAME[kind], 10.5, MUTED)
        lx += 34 + text_w(KIND_NAME[kind], 10.5)
    sc.line([(lx + 10, ly - 4), (lx + 40, ly - 4)], "#a0a8b3", 1.3, dash="4 4", arrow=True)
    sc.text(lx + 46, ly, "inferred from co-mention (check)", 10.5, MUTED)
    return sc


# ---------------------------------------------------------------------------
# Quiz card: one multiple-choice question; with reveal, the right option is green and the source is shown
# ---------------------------------------------------------------------------
def quiz_card(q: dict, reveal: bool = False, cite: str = "", w: float = 900) -> Scene:
    plain = lambda s: re.sub(r"[`*]", "", s or "")  # noqa: E731
    ql = _wrap(plain(q["q"]), (w - 64) * 0.86, 16, 4)  # drawn bold: wrap narrower than the regular-width measure
    ol = [_wrap(plain(o), w - 120, 14, 2) for o in q["opts"]]
    why = _wrap(plain(q.get("why", "")), w - 64, 13, 2) if reveal else []
    oh = [22 + 18 * len(x) for x in ol]
    h = 64 + 24 * len(ql) + 16 + sum(oh) + 10 * len(ol) + 30 + 19 * 2 + 14  # same height with and without the answer
    sc = Scene(w, h)
    sc.rect(0, 0, w, 44, fill=INK)
    sc.text(24, 28, f"Self-check quiz · {q.get('id', '')} · {q.get('kind', '')}", 15, WHITE, bold=True)
    sc.text(w - 24, 28, "answer" if reveal else "what do you think?", 13, tint(HILITE, 0.2) if not reveal else tint(GREEN, 0.5), "end")
    y = 72
    for line in ql:
        sc.text(32, y, line, 16, INK, bold=True)
        y += 24
    y += 6
    for i, (lines, hh) in enumerate(zip(ol, oh)):
        right = reveal and i == q["ans"]
        fade = reveal and not right
        sc.rect(32, y, w - 64, hh, fill=tint(GREEN, 0.82) if right else PANEL, stroke=GREEN if right else GRID,
                sw=2.5 if right else 1, rx=8)
        sc.circle(56, y + hh / 2, 13, fill=GREEN if right else (WHITE if fade else BLUE), stroke=GRID if fade else None)
        sc.text(56, y + hh / 2 + 5, "✓" if right else "ABCD"[i], 13, WHITE if not fade else MUTED, "middle", bold=True)
        for k, line in enumerate(lines):
            sc.text(82, y + hh / 2 + 5 - 9 * (len(lines) - 1) + 18 * k, line, 14, MUTED if fade else INK)
        y += hh + 10
    if reveal:
        y += 14
        for line in why:
            sc.text(32, y, line, 13, INK)
            y += 19
        sc.text(32, y + 6, f"Source: {cite}" if cite else "", 12, MUTED, italic=True)
    else:
        sc.text(32, y + 10, "Pick an answer; it appears in a moment.", 12, MUTED, italic=True)
    return sc
