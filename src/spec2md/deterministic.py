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
    end = -1  # last page of the previous (possibly already stitched) table
    for t in doc.tables:
        prev = out[-1] if out else None
        own_caption = bool(t.caption) and "continued" not in t.caption.lower() and t.caption != prev_caption(prev)
        # Same header is not enough: field tables of two registers look alike, so stay in one section.
        cont = prev is not None and not own_caption and t.page in (end, end + 1) and len(t.header) == len(prev.header) and (
            t.sec == prev.sec or "continued" in t.caption.lower()) and (
            [_norm(x) for x in t.header] == [_norm(x) for x in prev.header]
            or "continued" in t.caption.lower()
            or (not t.caption and not _roles(t.header, ROLE) and _roles(prev.header, ROLE))
        )
        if cont:
            same_header = [_norm(x) for x in t.header] == [_norm(x) for x in prev.header]
            if not same_header:
                prev.rows.append(t.header)
                prev.line_ids.append(t.line_ids[0])
            prev.rows.extend(t.rows)
            prev.line_ids.extend(t.line_ids[1:])
        else:
            out.append(t)
        end = t.page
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
    if {"name", "access", "reset"} <= fr.keys() and "field" in _norm(t.header[fr["name"]]):
        return "fields"
    rr = _roles(t.header, REG_ROLE)
    if "name" in rr and "offset" in rr:
        offs = [_col(row, rr, "offset") for row in t.rows]
        if offs and sum(bool(re.match(r"^(0x|')?[0-9a-f_]+h?$", o, re.I)) for o in offs) >= 0.6 * len(offs):
            return "regmap"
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
    sig_tables = [t for t in doc.tables if classify(doc, t) == "signals"]
    for t in doc.tables:
        kind = classify(doc, t)
        facts["table_kinds"][t.id] = kind
        if kind == "signals":
            _signals(doc, t, facts, multi=len(sig_tables) > 1)
        elif kind == "regmap":
            _regmap(t, facts)
        elif kind == "fields":
            _fields(doc, t, facts)
        elif kind == "glossary":
            r = _roles(t.header, {"term": ["term", "acronym", "abbreviation"], "desc": ROLE["desc"]})
            for row, lid in zip(t.rows, t.line_ids[1:]):
                term, mean = _col(row, r, "term"), _col(row, r, "desc")
                if term and mean:
                    facts["glossary"].append({"term": term, "meaning": mean, "s": [lid]})
    _group_signals(facts["signals"])
    _figure_registers(doc, facts)
    _register_descriptions(doc, facts)
    _glossary_from_text(doc, facts)
    return facts


def _signals(doc: SpecDoc, t: Table, facts: dict, multi: bool) -> None:
    r = _roles(t.header, ROLE)
    table_group = ""
    if multi:
        table_group = re.sub(r"^(table\s*[\d\.\-]+\s*[:\.\-–]?\s*)", "", t.caption, flags=re.I) or doc.sections[t.sec].title
    # A "Source"/"Driver" column names the block that drives each signal. With exactly two drivers
    # it is a link between two blocks: the one the text talks about more is the design being described,
    # so its direction is IN/OUT like a port table, and the driver goes into the description.
    drivers = {_col(row, r, "dir") for row in t.rows} - {""}
    dut = ""
    if len(drivers) == 2 and not any(d.lower() in DIRS for d in drivers):
        # ponytail: mention count picks the design; a spec about the other side would need a flag.
        dut = max(sorted(drivers), key=lambda d: sum(len(re.findall(rf"\b{re.escape(d)}\b", l.text)) for l in doc.lines))
    for row, lid in zip(t.rows, t.line_ids[1:]):
        name = _col(row, r, "name")
        if not name or _norm(name) in {"name", "signal"}:
            continue
        d, desc = _col(row, r, "dir"), _col(row, r, "desc")
        if dut and d:
            d, desc = ("out" if d == dut else "in"), f"{desc} (driven by {d})".strip()
        facts["signals"].append({
            "n": name, "dir": DIRS.get(d.lower(), d.upper()), "w": _width(_col(row, r, "width")) or "1?",
            "clk": _col(row, r, "clock"), "rst": _col(row, r, "reset"), "d": desc,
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


def _fields(doc: SpecDoc, t: Table, facts: dict) -> None:
    # Parent register: a known register name in the caption/section title, else the caption itself.
    ctx = f"{t.caption} {doc.sections[t.sec].title}"
    short = re.search(r"\(([A-Za-z]\w*)\s*[,)]", ctx)  # "Debug Module Control (dmcontrol, at 0x10)"
    parent = next((reg["n"] for reg in facts["registers"] if re.search(rf"\b{re.escape(reg['n'])}\b", ctx, re.I)
                   or (short and f"({short.group(1).lower()})" in reg["n"].lower())), "")
    if not parent:
        m = re.search(r"\b([A-Z][A-Z0-9_]{1,30})\b\s*(register|reg)?", ctx)
        parent = m.group(1) if m else (doc.sections[t.sec].title or f"Table {t.id}")
    reg = _find_reg(facts, parent)
    fr = _roles(t.header, FIELD_ROLE)
    layout = {} if "bits" in fr else _layout_bits(doc, t.line_ids[0])
    for row, lid in zip(t.rows, t.line_ids[1:]):
        name = _col(row, fr, "name") or "-"
        if "bits" in fr:
            m = BITS.match(_col(row, fr, "bits"))
            if not m:
                continue
            a = int(m.group(1))
            b = int(m.group(2)) if m.group(2) is not None else a
            msb, lsb = max(a, b), min(a, b)
        elif _norm(name) in {"-", "field", "field name", "name"}:
            continue
        else:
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
    for txt in rows:
        one = re.fullmatch(r"(\d+) (\d+) ([A-Za-z]\w*)", txt)  # a single full-width field: "31 0 data"
        if one:
            return {one.group(3).lower(): (int(one.group(1)), int(one.group(2)))}
    names: list[str] = []
    widths: list[int] = []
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


REG_FIGURE = re.compile(r"^(?:Figure|Fig\.)\s*(\d+)[.:]\s*(.*\b(?:register|portion)\b.*)", re.I)


def _figure_registers(doc: SpecDoc, facts: dict) -> None:
    """Specs that draw each register as a figure, with no field table (e.g. the RISC-V privileged spec).
    One register per CSR name; of its variants (HSXLEN=32/64) the widest layout wins."""
    caps = {int(m.group(1)): (l, m.group(2)) for l in doc.lines if l.kind == "cap" and (m := REG_FIGURE.match(l.text))}
    if not caps or not doc.source.lower().endswith(".pdf"):
        return
    from . import ingest
    try:
        figs = ingest.pdf_register_figures(doc.source, {l.page for l, _ in caps.values()})
    except Exception:  # noqa: BLE001 - ponytail: no figure registers beats losing the whole guide
        return
    for n, fields in sorted(figs.items()):
        if n not in caps:
            continue
        line, cap = caps[n]
        name = re.sub(r"\s+(when|for)\b.*$", "", cap).strip().rstrip(".")
        # CSR name: "(hstatus)" in the caption, "portion (bits 15:0) of hvip", else the one in the section
        # heading ("Hypervisor Time Delta (htimedelta) Register"); never a guess from plain words.
        head = re.findall(r"\(([a-z][a-z0-9]{2,})\)", doc.sections[line.sec].title)
        m = re.search(r"\(([a-z][a-z0-9]{2,})\)", name) or re.search(r"\bof\s+([a-z][a-z0-9]{2,})$", name)
        short = m.group(1) if m else head[0] if len(head) == 1 else ""
        if "portion" in name:
            bits = re.search(r"bits\s+[\d:]+", name)
            name = f"{short} (standard {bits.group(0) if bits else 'portion'})"
        elif short and f"({short})" not in name:
            name = re.sub(rf"\s+{short}\b", "", name) + f" ({short})"
        reg = next((r for r in facts["registers"] if short and f"({short})" in r["n"].lower()), None) or _find_reg(facts, name)
        if reg["fields"] and max(x["msb"] or 0 for x in reg["fields"]) >= fields[0][1]:
            continue  # a field table or a wider variant already gave the layout
        reg["fields"] = [{"n": f, "msb": hi, "lsb": lo, "acc": "", "rst": "", "d": "", "s": [line.id]} for f, hi, lo in fields]
        reg["s"].append(line.id)


def _register_descriptions(doc: SpecDoc, facts: dict) -> None:
    """Register map tables often list only name + offset; take the first sentence of the register's own section."""
    for reg in facts["registers"]:
        if reg["d"]:
            continue
        long = reg["n"].split(" (")[0].strip().lower()
        short = re.search(r"\(([a-z][a-z0-9]{2,})\)", reg["n"])
        sec = next((s for s in doc.sections if s.idx and len(long) > 3 and s.title.lower().startswith(long)), None) or \
            next((s for s in doc.sections if s.idx and short and re.search(rf"\({short.group(1)}\b", s.title)), None)
        ln = sec and next((l for l in doc.lines if l.sec == sec.idx and l.kind == "p" and len(l.text) > 20), None)
        if ln:
            reg["d"] = re.split(r"(?<=[a-z0-9)])\.\s", ln.text, maxsplit=1)[0].rstrip(".") + "."
            reg["s"].append(ln.id)


ACR = re.compile(r"\b([A-Z][A-Za-z0-9]{0,2}[A-Z][A-Z0-9]{0,6}s?)\b")
LONG_THEN_ACR = re.compile(r"((?:[A-Za-z][\w\-/]*\s+){1,8})\(([A-Z][A-Za-z0-9]{1,9})\)")
ACR_THEN_LONG = re.compile(r"\b([A-Z][A-Z0-9]{1,9})\s+\(([A-Za-z][\w\-/ ]{3,80})\)")
SMALL = {"of", "and", "the", "for", "to", "in", "on", "a", "an", "with", "by"}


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
    for ln in doc.lines:
        if ln.kind == "t":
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
        for a in ACR.findall(ln.text):
            if a in STOP_ACR or a.lower() in sig_names or a.lower() in known or a.rstrip("s").lower() in known:
                continue
            uses[a] += 1
            first.setdefault(a, ln.id)
    facts["undefined_acronyms"] = [{"term": a, "uses": n, "s": [first[a]]} for a, n in uses.most_common(25) if n >= 3]
