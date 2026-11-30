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

    def match_sections(self, queries: list[str]) -> set[int]:
        """Return section indices matching any query (number, chapter/appendix, or title substring) plus their subtrees."""
        matched: set[int] = set()
        for raw_q in queries:
            q = raw_q.strip().lstrip("§").strip()
            if not q:
                continue
            ql = q.lower()
            is_num_query = bool(re.match(r"^(?:\d+(?:\.\d+)*|[A-Z](?:\.\d+)*)$", q, re.I))
            ch_re = re.compile(rf"^(?:chapter|appendix)\s+{re.escape(q)}(?:\b|[:.])", re.I)
            for i, s in enumerate(self.sections):
                if i == 0:
                    continue
                nl = s.num.lower()
                tl = s.title.lower()
                hit = (
                    (nl and (nl == ql or nl.startswith(ql + ".")))
                    or bool(ch_re.match(s.title))
                    or (not is_num_query and (ql in tl or ql in f"{nl} {tl}".strip()))
                )
                if hit:
                    matched.add(i)
                    for j in range(i + 1, len(self.sections)):
                        if self.sections[j].level <= s.level:
                            break
                        matched.add(j)
        return matched

    def slice(self, sections: list[str] | None = None, pages: set[int] | None = None) -> "SpecDoc":
        """Return a new SpecDoc restricted to the selected sections and/or 1-based pages, preserving PDF page numbers."""
        keep_secs = self.match_sections(sections) if sections else None
        if sections and not keep_secs:
            raise ValueError(f"No sections matched: {', '.join(sections)}")

        def keep_line(ln: Line) -> bool:
            if keep_secs is not None and ln.sec not in keep_secs:
                return False
            if pages is not None and ln.page not in pages:
                return False
            return True

        kept_lines = [l for l in self.lines if keep_line(l)]
        if not kept_lines:
            raise ValueError("Selected section/page filter matched no content.")
        used_old_secs = {l.sec for l in kept_lines}
        if keep_secs is not None:
            used_old_secs |= keep_secs

        new_secs = [Section(0, "", "Front matter", 0, self.sections[0].page)]
        sec_map = {0: 0}
        for old in self.sections[1:]:
            if old.idx in used_old_secs:
                ni = len(new_secs)
                sec_map[old.idx] = ni
                new_secs.append(Section(ni, old.num, old.title, old.level, old.page, -1))

        new_lines: list[Line] = []
        line_map: dict[int, int] = {}
        for old_l in kept_lines:
            nid = len(new_lines)
            line_map[old_l.id] = nid
            ns = sec_map.get(old_l.sec, 0)
            new_lines.append(Line(nid, old_l.page, ns, old_l.text, old_l.kind))
            if old_l.kind == "h" and new_secs[ns].line_id == -1:
                new_secs[ns].line_id = nid

        new_tables: list[Table] = []
        for t in self.tables:
            if not t.line_ids or t.line_ids[0] not in line_map:
                continue
            rows, lids = [], [line_map[t.line_ids[0]]]
            for r, oid in zip(t.rows, t.line_ids[1:]):
                if oid in line_map:
                    rows.append(r)
                    lids.append(line_map[oid])
            if rows:
                new_tables.append(Table(len(new_tables), t.page, sec_map.get(t.sec, 0), t.caption, t.header, rows, lids))

        return SpecDoc(self.source, self.title, self.pages, self.parser, new_secs, new_lines, new_tables)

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


_JUNK = re.compile(r"[\x00-\x08\x0e-\x1f\x7f\u00ad\u200b-\u200d\ufeff\ue000-\uf8ff]")


def clean(text: str) -> str:
    text = _JUNK.sub("", text)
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
