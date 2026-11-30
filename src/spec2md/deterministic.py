"""Stage 2: everything that can be extracted without a model (zero tokens).

- stitch tables split across pages
- signal / port tables      -> facts["signals"]
- register maps and fields  -> facts["registers"]
- glossary tables and "Long Name (ACR)" definitions -> facts["glossary"]
"""
from __future__ import annotations

import collections
import re

from .ir import SpecDoc, Table

ROLE = {
    "name": ["signal name", "port name", "signal", "port", "pin", "name"],
    "dir": ["direction", "dir", "i/o", "io", "type", "source", "driver", "driven by"],
    "width": ["width", "bit width", "# bits", "bits", "size", "msb:lsb"],
    "clock": ["clock domain", "clock", "clk", "domain"],
    "reset": ["reset value", "reset", "default", "init"],
    "desc": ["description", "desc", "function", "comment", "notes", "definition", "meaning"],
    "group": ["interface", "group", "bus"],
}
REG_ROLE = {
    "name": ["register name", "register", "mnemonic", "name"],
    "offset": ["offset", "address", "addr"],
    "access": ["access", "type", "attr", "r/w", "rw"],
    "reset": ["reset value", "reset", "default"],
    "desc": ["description", "desc", "function"],
}
FIELD_ROLE = {
    "bits": ["bits", "bit", "bit(s)", "position", "range", "msb:lsb"],
    "name": ["field name", "field", "name", "mnemonic"],
    "access": ["access", "type", "attr", "r/w", "rw"],
    "reset": ["reset value", "reset", "default"],
    "desc": ["description", "desc", "function"],
}
DIRS = {"in": "IN", "input": "IN", "i": "IN", "out": "OUT", "output": "OUT", "o": "OUT",
        "inout": "INOUT", "bidir": "INOUT", "io": "INOUT", "i/o": "INOUT", "bidirectional": "INOUT"}
ACCESS = re.compile(r"^(rw|ro|wo|w1c|w1s|rc|rs|r/w|r|w|rw1c|wc|rsvd|reserved)$", re.I)
BITS = re.compile(r"^\[?\s*(\d+)\s*(?::\s*(\d+))?\s*\]?$")
STOP_ACR = {"AND", "OR", "NOT", "XOR", "THE", "RW", "RO", "WO", "IN", "OUT", "INOUT", "TBD", "NA", "N/A",
            "OK", "ID", "IO", "MSB", "LSB", "NOTE", "LOW", "HIGH", "PAGE", "TABLE", "FIGURE", "SPEC"}


def _norm(h: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9/#: ]", " ", h.lower())).strip()


def _roles(header: list[str], roles: dict) -> dict[str, int]:
    """Map role -> column index; exact matches win over substring matches."""
    got: dict[str, int] = {}
    hn = [_norm(h) for h in header]
    for exact in (True, False):
        for role, keys in roles.items():
            if role in got:
                continue
            for k in keys:
                for i, h in enumerate(hn):
                    if i in got.values():
                        continue
                    if (h == k) if exact else (re.search(rf"\b{re.escape(k)}\b", h) is not None):
                        got[role] = i
                        break
                if role in got:
                    break
    return got


def _col(row: list[str], roles: dict, key: str) -> str:
    i = roles.get(key)
    return row[i].strip() if i is not None and i < len(row) else ""


def prev_caption(t: Table | None) -> str:
    return t.caption if t else ""


def stitch_tables(doc: SpecDoc) -> None:
    """Merge a table into the previous one when it continues on the next page."""
    out: list[Table] = []
    end_pages: list[int] = []
    for t in doc.tables:
        prev = out[-1] if out else None
        prev_end = end_pages[-1] if end_pages else -1
        is_continued = "continued" in t.caption.lower()
        own_caption = bool(t.caption) and not is_continued and t.caption != prev_caption(prev)
        same_sec = prev is not None and (t.sec == prev.sec or is_continued)
        cont = (
            prev is not None
            and not own_caption
            and same_sec
            and t.page in (prev_end, prev_end + 1)
            and len(t.header) == len(prev.header)
            and (
                [_norm(x) for x in t.header] == [_norm(x) for x in prev.header]
                or is_continued
                or (not t.caption and not _roles(t.header, ROLE) and _roles(prev.header, ROLE))
            )
        )
        if cont:
            same_header = [_norm(x) for x in t.header] == [_norm(x) for x in prev.header]
            if not same_header:
                prev.rows.append(t.header)
                prev.line_ids.append(t.line_ids[0])
            prev.rows.extend(t.rows)
            prev.line_ids.extend(t.line_ids[1:])
            end_pages[-1] = max(prev_end, t.page)
        else:
            out.append(t)
            end_pages.append(t.page)
    doc.tables = out


def _width(raw: str) -> str:
    m = BITS.match(raw)
    if m and m.group(2) is not None:
        return str(abs(int(m.group(1)) - int(m.group(2))) + 1)
    return raw


def classify(doc: SpecDoc, t: Table) -> str:
    r = _roles(t.header, ROLE)
    dirs = [_col(row, r, "dir").lower() for row in t.rows] if "dir" in r else []
    dir_ok = bool(dirs) and sum(d in DIRS for d in dirs) >= 0.6 * len(dirs)
    if "name" in r and dir_ok:
        return "signals"
    fr = _roles(t.header, FIELD_ROLE)
    if "bits" in fr and ("access" in fr or "reset" in fr):
        bits = [_col(row, fr, "bits") for row in t.rows]
        if bits and sum(bool(BITS.match(b)) for b in bits) >= 0.6 * len(bits):
            return "fields"
    rr = _roles(t.header, REG_ROLE)
    if "name" in rr and "offset" in rr:
        offs = [_col(row, rr, "offset") for row in t.rows]
        if offs and sum(bool(re.match(r"^(0x|')?[0-9a-f_]+h?$", o, re.I)) for o in offs) >= 0.6 * len(offs):
            return "regmap"
    if "name" in fr and "access" in fr and "reset" in fr and "field" in _norm(t.header[fr["name"]]):
        return "fields"
    hn = " ".join(_norm(h) for h in t.header)
    if re.search(r"term|acronym|abbreviation", hn) and re.search(r"meaning|definition|description", hn):
        return "glossary"
    title = (doc.sections[t.sec].title + " " + t.caption).lower()
    if "name" in r and "width" in r and re.search(r"signal|port|interface|pin", title):
        return "signals"
    return "other"


def extract(doc: SpecDoc) -> dict:
    stitch_tables(doc)
    facts: dict = {"signals": [], "registers": [], "glossary": [], "table_kinds": {}}
    classified = [(t, classify(doc, t)) for t in doc.tables]
    sig_tables = [t for t, k in classified if k == "signals"]
    for t, kind in classified:
        facts["table_kinds"][t.id] = kind
        if kind == "signals":
            _signals(doc, t, facts, multi=len(sig_tables) > 1)
        elif kind == "regmap":
            _regmap(t, facts)
        elif kind == "glossary":
            r = _roles(t.header, {"term": ["term", "acronym", "abbreviation"], "desc": ROLE["desc"]})
            for row, lid in zip(t.rows, t.line_ids[1:]):
                term, mean = _col(row, r, "term"), _col(row, r, "desc")
                if term and mean:
                    facts["glossary"].append({"term": term, "meaning": mean, "s": [lid]})
    for t, kind in classified:
        if kind == "fields":
            _fields(doc, t, facts)
    _group_signals(facts["signals"])
    _register_descriptions(doc, facts)
    _glossary_from_text(doc, facts)
    return facts


def _register_descriptions(doc: SpecDoc, facts: dict) -> None:
    """Register map tables often list only name + offset; take the first sentence of the register's own section."""
    for reg in facts["registers"]:
        if reg["d"]:
            continue
        long = reg["n"].split(" (")[0].strip().lower()
        sec = next((s for s in doc.sections if s.idx and len(long) > 3 and s.title.lower().startswith(long)), None)
        ln = sec and next((l for l in doc.lines if l.sec == sec.idx and l.kind == "p" and len(l.text) > 20), None)
        if ln:
            reg["d"] = re.split(r"(?<=[a-z0-9)])\.\s", ln.text, maxsplit=1)[0].rstrip(".") + "."
            reg["s"].append(ln.id)


def _signals(doc: SpecDoc, t: Table, facts: dict, multi: bool) -> None:
    r = _roles(t.header, ROLE)
    table_group = ""
    if multi:
        table_group = re.sub(r"^(table\s*[\d\.\-]+\s*[:\.\-–]?\s*)", "", t.caption, flags=re.I) or doc.sections[t.sec].title
    # A "Source"/"Driver" column names the block that drives the signal. With exactly two
    # drivers it is a point-to-point link, so the direction is "A→B".
    drivers = sorted({_col(row, r, "dir") for row in t.rows} - {""}, key=str.lower)
    p2p = len(drivers) == 2 and not any(d.lower() in DIRS for d in drivers)
    for row, lid in zip(t.rows, t.line_ids[1:]):
        name = _col(row, r, "name")
        if not name or _norm(name) in {"name", "signal"}:
            continue
        d = _col(row, r, "dir")
        if p2p and d:
            dirn = f"{d}→{drivers[1 - drivers.index(d)]}"
        else:
            dirn = DIRS.get(d.lower(), d.upper())
        facts["signals"].append({
            "n": name, "dir": dirn, "w": _width(_col(row, r, "width")) or "1?",
            "clk": _col(row, r, "clock"), "rst": _col(row, r, "reset"), "d": _col(row, r, "desc"),
            "g": _col(row, r, "group") or table_group, "s": [lid], "o": "table",
        })


def _group_signals(sigs: list[dict]) -> None:
    prefixes = collections.Counter(s["n"].split("_")[0].lower() for s in sigs if "_" in s["n"])
    for s in sigs:
        if s["g"]:
            continue
        n = s["n"].lower()
        if re.search(r"(^|_)(clk|clock|rst|reset|rstn|rst_n|resetn)($|_)", n):
            s["g"] = "Clock & Reset"
        elif re.search(r"(^|_)(irq|int|intr|interrupt)($|_)", n):
            s["g"] = "Interrupts"
        elif "_" in n and prefixes[n.split("_")[0]] >= 2:
            s["g"] = n.split("_")[0] + "_* signals"
        else:
            s["g"] = "Other"


def _regmap(t: Table, facts: dict) -> None:
    r = _roles(t.header, REG_ROLE)
    for row, lid in zip(t.rows, t.line_ids[1:]):
        name = _col(row, r, "name")
        if not name:
            continue
        reg = _find_reg(facts, name)
        reg.update({k: v for k, v in {"off": _col(row, r, "offset"), "acc": _col(row, r, "access"),
                                       "rst": _col(row, r, "reset"), "d": _col(row, r, "desc")}.items() if v})
        reg["s"].append(lid)


def _find_reg(facts: dict, name: str) -> dict:
    for reg in facts["registers"]:
        if reg["n"].lower() == name.lower():
            return reg
    reg = {"n": name, "off": "", "acc": "", "rst": "", "d": "", "fields": [], "s": []}
    facts["registers"].append(reg)
    return reg


def _match_parent_reg(facts: dict, ctx: str) -> str:
    best = ("", 0)
    for reg in facts["registers"]:
        cands = [reg["n"]]
        m = re.search(r"\(([^()]+)\)", reg["n"])
        if m:
            cands.append(m.group(1).strip())
        for c in cands:
            if len(c) >= 2 and re.search(rf"\b{re.escape(c)}\b", ctx, re.I) and len(c) > best[1]:
                best = (reg["n"], len(c))
    return best[0]


def _fields(doc: SpecDoc, t: Table, facts: dict) -> None:
    # Parent register: a known register name in the caption/section title, else the caption itself.
    ctx = f"{t.caption} {doc.sections[t.sec].title}"
    parent = _match_parent_reg(facts, ctx)
    if not parent:
        m = re.search(r"\b([A-Z][A-Z0-9_]{1,30})\b\s*(register|reg)?", ctx)
        parent = m.group(1) if m else (doc.sections[t.sec].title or f"Table {t.id}")
    reg = _find_reg(facts, parent)
    fr = _roles(t.header, FIELD_ROLE)
    has_bits = "bits" in fr
    layout = {} if has_bits else _layout_bits(doc, t.line_ids[0])
    for row, lid in zip(t.rows, t.line_ids[1:]):
        if has_bits:
            m = BITS.match(_col(row, fr, "bits"))
            if not m:
                continue
            msb = int(m.group(1))
            lsb = int(m.group(2)) if m.group(2) is not None else msb
            msb, lsb = max(msb, lsb), min(msb, lsb)
            name = _col(row, fr, "name") or "-"
        else:
            name = _col(row, fr, "name")
            if not name or _norm(name) in {"field", "field name", "name"}:
                continue
            msb, lsb = layout.get(name.lower(), (None, None))
        reg["fields"].append({"n": name, "msb": msb, "lsb": lsb,
                              "acc": _col(row, fr, "access"), "rst": _col(row, fr, "reset"),
                              "d": _col(row, fr, "desc"), "s": [lid]})
    reg["s"].append(t.line_ids[0])


def _layout_bits(doc: SpecDoc, header_lid: int) -> dict[str, tuple[int, int]]:
    """Bit positions from a register diagram that the PDF flattened to text just above the field table:
    a row of field names ("a | b | c") followed by a row that starts with their widths, MSB first.
    Reserved slots are named "0". The widths must add up to a register size, else nothing is returned."""
    rows: list[str] = []
    for lid in range(header_lid - 1, max(-1, header_lid - 16), -1):
        ln = doc.line(lid)
        if ln is None or ln.kind in ("h", "t"):
            break
        rows.append(ln.text)
    rows.reverse()
    names: list[str] = []
    widths: list[int] = []
    for txt in rows:
        one = re.fullmatch(r"(\d+) (\d+) ([A-Za-z]\w*)", txt)  # a single full-width field: "31 0 data"
        if one:
            return {one.group(3).lower(): (int(one.group(1)), int(one.group(2)))}
    for txt, nxt in zip(rows, rows[1:]):
        cells = [c.strip() for c in txt.split("|")]
        nums = nxt.split()[:len(cells)]
        if len(cells) > 1 and len(nums) == len(cells) and all(n.isdigit() for n in nums):
            names += cells
            widths += [int(n) for n in nums]
    # ponytail: numeric widths only; XLEN-relative layouts (e.g. "XLEN - 5") are left without bits.
    if sum(widths) not in (8, 16, 32, 64, 128):
        return {}
    out, msb = {}, sum(widths) - 1
    for n, w in zip(names, widths):
        if n != "0":
            out[n.lower()] = (msb, msb - w + 1)
        msb -= w
    return out


ACR = re.compile(r"\b([A-Z][A-Za-z0-9]{0,2}[A-Z][A-Z0-9]{0,6}s?)\b")
LONG_THEN_ACR = re.compile(r"((?:[A-Za-z][\w\-/]*\s+){1,8})\(([A-Z][A-Za-z0-9]{1,9})\)")
ACR_THEN_LONG = re.compile(r"\b([A-Z][A-Z0-9]{1,9})\s+\(([A-Za-z][\w\-/ ]{3,80})\)")
SMALL = {"of", "and", "the", "for", "to", "in", "on", "a", "an", "with", "by"}
TOC_SEC = re.compile(r"\b(table of contents|contents|list of (tables|figures))\b", re.I)
DOT_LEADER = re.compile(r"(\.\s*){4,}")


def _initials_match(words: list[str], acr: str) -> str:
    acr_l = acr.rstrip("s").lower()
    for start in range(len(words) - 1, -1, -1):
        cand = words[start:]
        ini = "".join(w[0].lower() for w in cand if w.lower() not in SMALL)
        ini_all = "".join(w[0].lower() for w in cand)
        if ini == acr_l or ini_all == acr_l:
            return " ".join(cand)
    return ""


def _glossary_from_text(doc: SpecDoc, facts: dict) -> None:
    known = {g["term"].lower() for g in facts["glossary"]}
    sig_names = {s["n"].lower() for s in facts["signals"]}
    toc_secs = {s.idx for s in doc.sections if TOC_SEC.search(s.title)}
    for ln in doc.lines:
        if ln.kind == "t" or ln.sec in toc_secs or DOT_LEADER.search(ln.text):
            continue
        for m in LONG_THEN_ACR.finditer(ln.text):
            acr = m.group(2)
            long = _initials_match(m.group(1).split(), acr)
            if long and acr.lower() not in known:
                known.add(acr.lower())
                facts["glossary"].append({"term": acr, "meaning": long, "s": [ln.id]})
        for m in ACR_THEN_LONG.finditer(ln.text):
            acr, long = m.group(1), m.group(2).strip()
            if acr.lower() not in known and _initials_match(long.split(), acr):
                known.add(acr.lower())
                facts["glossary"].append({"term": acr, "meaning": long, "s": [ln.id]})
    # Frequent acronyms that are never defined: worth flagging for a newcomer.
    uses: collections.Counter = collections.Counter()
    first: dict[str, int] = {}
    for ln in doc.lines:
        if ln.sec in toc_secs or DOT_LEADER.search(ln.text):
            continue
        for a in ACR.findall(ln.text):
            if a in STOP_ACR or a.lower() in sig_names or a.lower() in known or a.rstrip("s").lower() in known:
                continue
            uses[a] += 1
            first.setdefault(a, ln.id)
    facts["undefined_acronyms"] = [{"term": a, "uses": n, "s": [first[a]]} for a, n in uses.most_common(25) if n >= 3]
