"""Intermediate representation shared by every stage.

Every piece of text gets a small integer line ID. Citations everywhere (and in
LLM answers) are line IDs, which map back to a page and a section. Citing IDs
instead of quoting text keeps LLM output short and makes grounding checkable.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field

HEADING_NUM = re.compile(r"^((?:\d+|[A-Z])(?:\.\d+)*)\.?\s+(\S.{0,100})$")


@dataclass
class Line:
    id: int
    page: int          # 1-based; 0 = unknown (DOCX, HTML, MD)
    sec: int           # index into SpecDoc.sections
    text: str
    kind: str = "p"    # h=heading, p=paragraph, li=list item, t=table row, cap=caption


@dataclass
class Section:
    idx: int
    num: str
    title: str
    level: int
    page: int
    line_id: int = -1

    @property
    def label(self) -> str:
        return f"§{self.num}" if self.num else self.title[:40]


@dataclass
class Table:
    id: int
    page: int
    sec: int
    caption: str
    header: list[str]
    rows: list[list[str]]
    line_ids: list[int] = field(default_factory=list)  # header row first, then one per row


@dataclass
class SpecDoc:
    source: str
    title: str
    pages: int
    parser: str
    sections: list[Section] = field(default_factory=list)
    lines: list[Line] = field(default_factory=list)
    tables: list[Table] = field(default_factory=list)

    # -- lookups ---------------------------------------------------------
    def line(self, lid: int) -> Line | None:
        if 0 <= lid < len(self.lines) and self.lines[lid].id == lid:
            return self.lines[lid]
        return None

    def section_text(self, sec: int) -> str:
        return "\n".join(l.text for l in self.lines if l.sec == sec)

    def _span(self, num: str) -> range:
        """Sections of chapter/section `num` (e.g. "3", "A.3"), as a contiguous range of section indexes.
        Numbered list items can parse as headings ("3 Do at least one of:"), so the span runs from the
        "Chapter 3." heading (or the first 3.x section) to the last 3.x section, not over every "3"."""
        kids = [s.idx for s in self.sections if s.num.startswith(num + ".")]
        if not kids:
            exact = [s.idx for s in self.sections if s.num == num]
            if not exact:
                raise ValueError(f"No section numbered {num}")
            return range(exact[0], exact[0] + 1)
        head = re.compile(rf"^(chapter|appendix)\s+{re.escape(num)}\b", re.I)
        lo = next((s.idx for s in self.sections[kids[0]::-1] if head.match(s.title)), kids[0])
        return range(lo, kids[-1] + 1)

    def slice(self, sections: list[str]) -> "SpecDoc":
        """Only the given chapters/sections (with their subsections); line and table IDs are renumbered."""
        keep = sorted({i for n in sections for i in self._span(n)})
        smap = {old: new for new, old in enumerate(keep, 1)}
        lines = [l for l in self.lines if l.sec in smap]
        lmap = {l.id: new for new, l in enumerate(lines)}
        out = SpecDoc(self.source, self.title, self.pages, self.parser, [Section(0, "", "Front matter", 0, 1)])
        out.sections += [Section(smap[s.idx], s.num, s.title, s.level, s.page, lmap.get(s.line_id, -1))
                         for s in self.sections if s.idx in smap]
        out.lines = [Line(lmap[l.id], l.page, smap[l.sec], l.text, l.kind) for l in lines]
        tables = [t for t in self.tables if t.sec in smap]
        out.tables = [Table(i, t.page, smap[t.sec], t.caption, t.header, t.rows, [lmap[x] for x in t.line_ids])
                      for i, t in enumerate(tables)]
        return out

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def from_json(cls, s: str) -> "SpecDoc":
        d = json.loads(s)
        return cls(
            source=d["source"], title=d["title"], pages=d["pages"], parser=d["parser"],
            sections=[Section(**x) for x in d["sections"]],
            lines=[Line(**x) for x in d["lines"]],
            tables=[Table(**x) for x in d["tables"]],
        )


def clean(text: str) -> str:
    text = text.replace("­", "").replace("​", "")
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return text.strip()


class DocBuilder:
    """Parsers call add_heading / add_text / add_table in reading order."""

    def __init__(self, source: str, parser: str):
        self.doc = SpecDoc(source=source, title="", pages=0, parser=parser)
        self.doc.sections.append(Section(0, "", "Front matter", 0, 1))
        self._cur = 0

    def _line(self, text: str, page: int, kind: str) -> int:
        lid = len(self.doc.lines)
        self.doc.lines.append(Line(lid, page, self._cur, text, kind))
        self.doc.pages = max(self.doc.pages, page)
        return lid

    def add_heading(self, text: str, level: int | None, page: int) -> None:
        text = clean(text)
        if not text:
            return
        num, title = "", text
        m = HEADING_NUM.match(text)
        if m:
            num, title = m.group(1), m.group(2).strip()
            if level is None:
                level = num.count(".") + 1
        sec = Section(len(self.doc.sections), num, title, level or 1, page)
        self.doc.sections.append(sec)
        self._cur = sec.idx
        sec.line_id = self._line(text, page, "h")
        if not self.doc.title and (level or 1) <= 1 and not num:
            self.doc.title = title

    def add_text(self, text: str, page: int, kind: str = "p") -> None:
        text = clean(text)
        if text:
            self._line(text, page, kind)

    def add_table(self, rows: list[list[str]], page: int, caption: str = "") -> None:
        rows = [[clean(c or "") for c in r] for r in rows if r and any((c or "").strip() for c in r)]
        if len(rows) < 2:
            for r in rows:
                self.add_text(" | ".join(r), page, "p")
            return
        width = max(len(r) for r in rows)
        rows = [r + [""] * (width - len(r)) for r in rows]
        t = Table(len(self.doc.tables), page, self._cur, clean(caption), rows[0], rows[1:])
        for r in rows:  # line_ids[0] is the header row, line_ids[i+1] is rows[i]
            t.line_ids.append(self._line(" | ".join(r), page, "t"))
        self.doc.tables.append(t)

    def finish(self, title_hint: str = "") -> SpecDoc:
        if not self.doc.title:
            self.doc.title = title_hint
        return self.doc
