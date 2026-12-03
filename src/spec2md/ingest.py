"""Stage 1: turn a spec file into a SpecDoc.

Parsers:
  docling  IBM Docling (best layout/table fidelity; optional install; --vlm for scans)
  basic    pdfplumber / python-docx / stdlib HTML / Markdown (light, always available)
  auto     docling if installed, else basic
"""
from __future__ import annotations

import collections
import re
import statistics
import sys
from html.parser import HTMLParser
from pathlib import Path

from .ir import HEADING_NUM, DocBuilder, SpecDoc, clean

SUPPORTED = {".pdf", ".docx", ".html", ".htm", ".md", ".markdown", ".txt"}
BULLET = re.compile(r"^([\u2022\u25cf\u25e6\u2023\u2043\-\*\u2013]|\(?\d{1,2}[\)\.]|\(?[a-z][\)\.])\s+")
CAPTION = re.compile(r"^(Table|Figure|Fig\.)\s*\d+[\.\-:\d]*\s*[:\.\-\u2013]?\s*", re.I)
PAGE_NO = re.compile(r"^(page\s*)?\d+(\s*(of|/)\s*\d+)?$", re.I)


def load(path: str | Path, parser: str = "auto", vlm: bool = False) -> SpecDoc:
    path = Path(path)
    ext = path.suffix.lower()
    if ext not in SUPPORTED:
        raise ValueError(f"Unsupported file type {ext}. Supported: {', '.join(sorted(SUPPORTED))}")
    if parser in ("auto", "docling") and ext in {".pdf", ".docx", ".html", ".htm"}:
        try:
            return _docling(path, vlm)
        except ImportError:
            if parser == "docling":
                raise SystemExit("Docling is not installed: pip install 'spec2md[docling]'")
        except Exception as e:  # noqa: BLE001 - fall back rather than fail the run
            print(f"[spec2md] Docling failed ({e}); falling back to the basic parser", file=sys.stderr)
    if ext == ".pdf":
        return _pdf(path)
    if ext == ".docx":
        return _docx(path)
    if ext in {".html", ".htm"}:
        return _html(path)
    return _markdown(path)


# --------------------------------------------------------------------------
# Docling
# --------------------------------------------------------------------------
def _docling(path: Path, vlm: bool) -> SpecDoc:
    from docling.document_converter import DocumentConverter  # noqa: F401 (ImportError -> fallback)

    if vlm:
        from docling.datamodel.base_models import InputFormat
        from docling.document_converter import PdfFormatOption
        from docling.pipeline.vlm_pipeline import VlmPipeline
        conv = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_cls=VlmPipeline)})
    else:
        conv = DocumentConverter()
    ddoc = conv.convert(str(path)).document
    b = DocBuilder(str(path), "docling-vlm" if vlm else "docling")
    pending_caption = ""
    for item, level in ddoc.iterate_items():
        label = str(getattr(item, "label", "")).split(".")[-1].lower()
        page = item.prov[0].page_no if getattr(item, "prov", None) else 0
        if label in {"page_header", "page_footer"}:
            continue
        if label == "table":
            try:
                df = item.export_to_dataframe(doc=ddoc)
            except TypeError:
                df = item.export_to_dataframe()
            rows = [[str(c) for c in df.columns]] + [[str(v) for v in r] for r in df.values.tolist()]
            cap = ""
            try:
                cap = item.caption_text(ddoc)
            except Exception:  # noqa: BLE001
                pass
            b.add_table(rows, page, cap or pending_caption)
            pending_caption = ""
            continue
        text = getattr(item, "text", "") or ""
        if not text.strip():
            continue
        if label in {"title", "section_header"}:
            b.add_heading(text, None if HEADING_NUM.match(clean(text)) else max(1, int(level or 1)), page)
        elif label == "caption":
            pending_caption = text
            b.add_text(text, page, "cap")
        elif label == "list_item":
            b.add_text(text, page, "li")
        else:
            b.add_text(text, page)
    return b.finish(path.stem)


# --------------------------------------------------------------------------
# PDF (pdfplumber)
# --------------------------------------------------------------------------
def _pdf(path: Path) -> SpecDoc:
    import pdfplumber

    raw: list[list[tuple]] = []  # per page: (top, kind, payload, size, bold)
    sizes: list[float] = []
    with pdfplumber.open(str(path)) as pdf:
        for page in pdf.pages:
            items = []
            tables = page.find_tables()
            boxes = [t.bbox for t in tables]

            def outside(o, boxes=boxes):
                if o.get("object_type") != "char":
                    return True
                return not any(x0 - 1 <= o["x0"] and o["x1"] <= x1 + 1 and top - 1 <= o["top"] and o["bottom"] <= bot + 1
                               for x0, top, x1, bot in boxes)

            for ln in page.filter(outside).extract_text_lines(layout=False, strip=True):
                chars = ln.get("chars") or []
                size = statistics.median([c["size"] for c in chars]) if chars else 0
                bold = bool(chars) and sum("bold" in c.get("fontname", "").lower() for c in chars) > len(chars) / 2
                sizes.extend([size] * max(1, len(ln["text"]) // 20))
                items.append((ln["top"], "line", ln["text"], size, bold))
            for t in tables:
                items.append((t.bbox[1], "table", t.extract(), 0, False))
            items.sort(key=lambda x: x[0])
            raw.append(items)
    body = statistics.median(sizes) if sizes else 10.0

    # Repeated headers/footers: same normalised text on many pages.
    norm = lambda s: re.sub(r"\d+", "#", s.strip().lower())  # noqa: E731
    counts = collections.Counter()
    for items in raw:
        counts.update({norm(t) for _, k, t, _, _ in items if k == "line"})
    npages = len(raw)
    boiler = {k for k, v in counts.items() if npages >= 3 and v >= max(3, 0.4 * npages)}

    b = DocBuilder(str(path), "basic-pdf")
    caption = ""
    for pno, items in enumerate(raw, 1):
        para, para_kind = "", "p"

        def flush():
            nonlocal para, para_kind
            if para:
                b.add_text(para, pno, para_kind)
            para, para_kind = "", "p"

        for _, kind, payload, size, bold in items:
            if kind == "table":
                flush()
                b.add_table(payload, pno, caption)
                caption = ""
                continue
            text = clean(payload)
            if not text or norm(text) in boiler or PAGE_NO.match(text) or not re.search(r"\w", text):
                continue  # no letter or digit: an icon glyph (e.g. a note-box symbol), not text
            # "3. If x is set:" at body size is a numbered list item, not chapter 3.
            top_level = re.match(r"^\d+\.?\s", text) is not None
            is_head = len(text) < 90 and not text.endswith((".", ",", ";", ":")) and (
                (HEADING_NUM.match(text) and (size >= body * (1.15 if top_level else 0.98) or bold)
                 and not re.match(r"^\d+(\.\d+)?\s*(ns|mhz|ghz|v|%)\b", text, re.I))
                or (size >= body * 1.25 and len(text.split()) <= 12)
            )
            if is_head:
                flush()
                last = b.doc.lines[-1] if b.doc.lines else None
                if last and last.kind == "h" and last.page == pno and last.text.count("(") > last.text.count(")"):
                    last.text += " " + text  # a long title wrapped mid-parenthesis: "... (non-ISA" + "extension)"
                    b.doc.sections[-1].title += " " + text
                    continue
                lvl = None if HEADING_NUM.match(text) else (1 if size >= body * 1.6 else 2)
                b.add_heading(text, lvl, pno)
                continue
            if CAPTION.match(text):
                flush()
                caption = text
                b.add_text(text, pno, "cap")
                continue
            if BULLET.match(text):
                flush()
                para, para_kind = BULLET.sub("", text), "li"
                continue
            if para and (not re.search(r"[\.:;!?]$", para) or text[:1].islower()) and len(para) < 700:
                para = (para[:-1] if para.endswith("-") and text[:1].islower() else para + " ") + text
            else:
                flush()
                para = text
        flush()
    return b.finish(path.stem)


# --------------------------------------------------------------------------
# DOCX
# --------------------------------------------------------------------------
def _docx(path: Path) -> SpecDoc:
    import docx
    from docx.table import Table as DTable
    from docx.text.paragraph import Paragraph

    d = docx.Document(str(path))
    b = DocBuilder(str(path), "basic-docx")
    caption = ""
    for el in d.element.body.iterchildren():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag == "p":
            p = Paragraph(el, d)
            style = (p.style.name if p.style is not None else "") or ""
            text = p.text
            if not text.strip():
                continue
            m = re.match(r"Heading\s*(\d)", style)
            if style == "Title":
                b.add_heading(text, 1, 0)
            elif m:
                b.add_heading(text, int(m.group(1)), 0)
            elif style.lower().startswith("caption") or CAPTION.match(text):
                caption = text
                b.add_text(text, 0, "cap")
            elif "list" in style.lower():
                b.add_text(text, 0, "li")
            else:
                b.add_text(text, 0)
        elif tag == "tbl":
            t = DTable(el, d)
            rows = []
            for r in t.rows:
                cells, prev = [], None
                for c in r.cells:  # merged cells repeat; keep them (column alignment)
                    cells.append(c.text)
                    prev = c
                rows.append(cells)
            b.add_table(rows, 0, caption)
            caption = ""
    return b.finish(path.stem)


# --------------------------------------------------------------------------
# HTML
# --------------------------------------------------------------------------
class _H(HTMLParser):
    BLOCK = {"p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "caption", "title", "pre", "dt", "dd", "div"}

    def __init__(self, b: DocBuilder):
        super().__init__()
        self.b, self.stack, self.buf = b, [], []
        self.table, self.row, self.cell, self.caption, self.skip = None, None, None, "", 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "nav", "footer"}:
            self.skip += 1
        elif tag == "table":
            self._flush()
            self.table = []
        elif tag == "tr" and self.table is not None:
            self.row = []
        elif tag in {"td", "th"} and self.row is not None:
            self.cell = []
        elif tag in self.BLOCK:
            self._flush()
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if tag in {"script", "style", "nav", "footer"}:
            self.skip = max(0, self.skip - 1)
        elif tag in {"td", "th"} and self.cell is not None:
            self.row.append(" ".join(self.cell))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.table.append(self.row)
            self.row = None
        elif tag == "table" and self.table is not None:
            self.b.add_table(self.table, 0, self.caption)
            self.table, self.caption = None, ""
        elif tag in self.BLOCK:
            self._flush(tag)

    def handle_data(self, data):
        if self.skip:
            return
        if self.cell is not None:
            self.cell.append(data)
        elif self.table is None:
            self.buf.append(data)

    def _flush(self, tag=None):
        text = clean(" ".join(self.buf))
        self.buf = []
        kind = tag or (self.stack[-1] if self.stack else "p")
        if self.stack and tag:
            self.stack.pop()
        if not text:
            return
        if kind in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self.b.add_heading(text, int(kind[1]), 0)
        elif kind == "title":
            if not self.b.doc.title:
                self.b.doc.title = text
        elif kind == "caption":
            self.caption = text
        else:
            self.b.add_text(text, 0, "li" if kind == "li" else "p")


def _html(path: Path) -> SpecDoc:
    b = DocBuilder(str(path), "basic-html")
    h = _H(b)
    h.feed(path.read_text(encoding="utf-8", errors="replace"))
    h._flush()
    return b.finish(path.stem)


# --------------------------------------------------------------------------
# Markdown / text
# --------------------------------------------------------------------------
def _markdown(path: Path) -> SpecDoc:
    b = DocBuilder(str(path), "basic-md")
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    para: list[str] = []
    caption, i, page = "", 0, 0

    def flush():
        if para:
            b.add_text(" ".join(para), page)
            para.clear()

    while i < len(lines):
        s = lines[i].strip()
        m_page = re.match(r"<!--\s*page\s+(\d+)\s*-->", s, re.I)
        if m_page:  # optional page markers keep citations useful for MD specs
            flush()
            page = int(m_page.group(1))
        elif s.startswith("|"):
            flush()
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                r = lines[i].strip().strip("|")
                if not re.fullmatch(r"[\s:\-|]+", r):
                    rows.append([c.strip() for c in r.split("|")])
                i += 1
            b.add_table(rows, page, caption)
            caption = ""
            continue
        elif s.startswith("#"):
            flush()
            lvl = len(s) - len(s.lstrip("#"))
            b.add_heading(s.lstrip("#").strip(), lvl, page)
        elif not s or s.startswith("```"):
            flush()
        elif CAPTION.match(s):
            flush()
            caption = s
            b.add_text(s, page, "cap")
        elif BULLET.match(s):
            flush()
            b.add_text(BULLET.sub("", s), page, "li")
        else:
            para.append(s)
        i += 1
    flush()
    return b.finish(path.stem)


FIG_CAPTION = re.compile(r"^(?:Figure|Fig\.)\s*(\d+)[\.:]\s*(.*)")


def pdf_figures(path: Path, out_dir: Path, pages: set[int]) -> list[dict]:
    """Crop the picture above each "Figure N." caption on the given pages to a PNG.

    Block diagrams and state machines are often only pictures, so the text parser keeps just
    their captions. Returns [{"n", "cap", "page", "file"}] in page order."""
    import pdfplumber

    figs = []
    with pdfplumber.open(str(path)) as pdf:
        for pno in sorted(p for p in pages if 1 <= p <= len(pdf.pages)):
            page = pdf.pages[pno - 1]
            for ln in page.extract_text_lines():
                m = FIG_CAPTION.match(ln["text"])
                above = [im for im in page.images if im["bottom"] <= ln["top"] + 2] if m else []
                if not above:
                    continue  # ponytail: raster figures only; a vector drawing stays a page link
                im = max(above, key=lambda i: i["bottom"])
                box = (max(0, im["x0"]), max(0, im["top"]), min(page.width, im["x1"]), min(page.height, im["bottom"]))
                out_dir.mkdir(parents=True, exist_ok=True)
                f = out_dir / f"figure-{m.group(1)}.png"
                page.crop(box).to_image(resolution=150).save(str(f))
                cap = re.split(r"(?<=[a-z0-9)])\.\s", clean(m.group(2)), maxsplit=1)[0].rstrip(".")
                figs.append({"n": int(m.group(1)), "cap": cap, "page": pno, "file": f})
    return figs


def _grid_fields(nums: list[dict], names: list[dict]) -> list[tuple[str, int, int]]:
    """One row of a register figure. Bit numbers sit on a uniform grid, so x maps to a bit. A 1-bit field
    prints one number and a wider one its msb and lsb, so "19 18" alone could be one field or two; the
    boundary between two names is the printed pair (k, k-1) closest to halfway between their centres."""
    bits = [(int(w["text"]), (w["x0"] + w["x1"]) / 2) for w in nums]
    cells = [(w["text"], (w["x0"] + w["x1"]) / 2) for w in names]
    (b0, x0), (b1, x1) = bits[0], bits[-1]
    if len(cells) == 1:
        return [(cells[0][0], b0, b1)] if b0 >= b1 else []
    if b0 <= b1 or x1 <= x0:
        return []
    at = lambda x: b0 - (x - x0) * (b0 - b1) / (x1 - x0)  # noqa: E731
    have = {b for b, _ in bits}
    out, hi = [], b0
    for (n, cx), (_, nx) in zip(cells, cells[1:]):
        lo_c, hi_c = at(nx), at(cx)
        ks = [k for k in have if k - 1 in have and k <= hi and lo_c <= k - 0.5 <= hi_c + 0.5]
        if not ks:
            return []
        k = min(ks, key=lambda k: abs(k - 0.5 - (lo_c + hi_c) / 2))
        out.append((n, hi, k))
        hi = k - 1
    return out + [(cells[-1][0], hi, b1)] if hi >= b1 else []


def _cells(row: list[dict]) -> list[dict]:
    """Words of a field-name row; words closer than a normal space belong to one name ("Synchronous Exceptions")."""
    out: list[dict] = []
    for w in row:
        if out and w["x0"] - out[-1]["x1"] < 6:
            out[-1] = {"text": out[-1]["text"] + " " + w["text"], "x0": out[-1]["x0"], "x1": w["x1"], "top": w["top"]}
        else:
            out.append(dict(w))
    return out


def pdf_register_figures(path: Path, pages: set[int]) -> dict[int, list[tuple[str, int, int]]]:
    """Register layouts drawn as figures instead of field tables (e.g. the RISC-V privileged spec):
    rows of bit numbers, each above a row of field names (and sometimes a row of widths), then a
    "Figure N. ..." caption. Returns {figure number: [(field, msb, lsb), ...]} with fields MSB first."""
    import pdfplumber

    digits = lambda r: bool(r) and all(w["text"].isdigit() for w in r)  # noqa: E731
    figs: dict[int, list] = {}
    with pdfplumber.open(str(path)) as pdf:
        for pno in sorted(p for p in pages if 1 <= p <= len(pdf.pages)):
            rows: list[list[dict]] = []
            for w in sorted(pdf.pages[pno - 1].extract_words(), key=lambda w: (round(w["top"]), w["x0"])):
                if rows and abs(rows[-1][0]["top"] - w["top"]) < 2:
                    rows[-1].append(w)
                else:
                    rows.append([w])
            rows.append([])
            fields: list = []
            used: set[int] = set()
            for i, row in enumerate(rows[:-1]):
                m = FIG_CAPTION.match(" ".join(w["text"] for w in row))
                if m:
                    # Keep only a clean layout: contiguous fields down to bit 0.
                    if fields and fields[-1][2] == 0 and all(a[2] == b[1] + 1 for a, b in zip(fields, fields[1:])):
                        figs[int(m.group(1))] = fields
                    fields = []
                    continue
                if i in used:
                    continue
                names = _cells(rows[i + 1])
                if digits(row) and (digits(rows[i + 1]) or len(row) < 2):
                    continue  # a widths row, or bit numbers of a row drawn differently: no field names here
                if not (digits(row) and names and names[0]["top"] - row[0]["top"] < 25
                        and not FIG_CAPTION.match(" ".join(c["text"] for c in names))):
                    fields = []  # text in between: what came before was not this caption's figure
                    continue
                used.add(i + 1)
                wrow = rows[i + 2] if i + 2 < len(rows) else []
                span = int(row[0]["text"]) - int(row[-1]["text"]) + 1
                if (digits(wrow) and len(wrow) == len(names) and wrow[0]["top"] - names[0]["top"] < 25
                        and sum(int(w["text"]) for w in wrow) == span):  # else it is the next row's bit numbers
                    used.add(i + 2)  # widths under the names: exact, even when the bit grid is not uniform
                    hi, got = int(row[0]["text"]), []
                    for c, w in zip(names, wrow):
                        got.append((c["text"], hi, hi - int(w["text"]) + 1))
                        hi -= int(w["text"])
                else:
                    got = _grid_fields(row, names)
                # A field split across two rows (VGEIN = 17:16 + 15:12) is one field.
                if got and fields and fields[-1][0] == got[0][0] and fields[-1][2] == got[0][1] + 1:
                    got[0] = (got[0][0], fields.pop()[1], got[0][2])
                fields += got
    return figs
