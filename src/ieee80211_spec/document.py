"""Assemble page layouts into the clauses and tables of one IEEE standard.

Rules (from the 802.11-2024 / 802.11be-2024 layouts):
- A clause starts at a bold line "<number> <title>": "36.3.20.4.3 Transmitter constellation error", the
  top-level "36. Extremely high throughput ...", or an annex subclause "B.4.1 ..." / "AA.1 ...". An annex
  starts at a bold "Annex B" line, followed by "(normative)" / "(informative)" and bold title lines.
  A clause's body runs until the next heading.
- Table of contents lines (dot leaders followed by a page number) are skipped.
- A table belongs to the nearest "Table <id>—<title>" line above it on the same page. The same id on the next
  page right after the table is a continuation (page-split table): its rows are appended and leading rows that
  repeat the first part's header rows are dropped. A region without a title continues the previous table only
  when it opens the next page with nothing in between and has the same number of columns. Any other untitled
  region is kept as body text of the current clause (and counted), never attached to an unrelated table.
  The same table id appearing again elsewhere (for example in an amendment's editing instructions) is stored as
  a separate occurrence "<id>#2", "<id>#3", ...
- Known limitation: Symbol-font glyphs in titles (for example a leading Greek letter) can be lost by the PDF
  text layer; the text is stored as extracted.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field

from ieee80211_spec.pdf_layout import PageLayout, TableBlock, TextLine

# A bare top-level number needs the trailing period, otherwise bold text such as "320 MHz ..." would start a clause.
CLAUSE_HEADING = re.compile(r"^(\d+(?:\.\d+)+|[A-Z]{1,2}(?:\.\d+)+|\d+(?=\.\s))\.?\s+(\S.*)$")
ANNEX_HEADING = re.compile(r"^Annex\s+([A-Z]{1,2})$")
ANNEX_STATUS = re.compile(r"^\((?:normative|informative)\)$")
TABLE_TITLE = re.compile(r"^Table\s+([A-Z]{0,2}\d+(?:\.\d+)?-\d+[a-z]?)\s*[—–-]+\s*(.*)$")
TOC_LINE = re.compile(r"(?:\.\s*){5,}\s*\S*\d+\s*$")
DOC_ID = re.compile(r"IEEE Std 802\.11[a-z]{0,3}-\d{4}")
CONTINUED = re.compile(r"^\(continued\)$", re.IGNORECASE)


@dataclass
class Clause:
    """One clause (or subclause, or annex) of the standard.

    Attributes:
        clause_id: Clause number, for example "27.3.21.4.3", or an annex letter such as "B".
        title: Heading text after the number.
        pdf_pages: PDF pages the clause spans, 1-based.
        printed_pages: Printed page numbers of those pages (None when unknown).
        body: Body lines, with "[Table <id>]" markers where tables sit.
    """

    clause_id: str
    title: str
    pdf_pages: list[int] = field(default_factory=list)
    printed_pages: list[str | None] = field(default_factory=list)
    body: list[str] = field(default_factory=list)

    @property
    def level(self) -> int:
        """Return the heading depth (number of dot-separated parts)."""
        return self.clause_id.count(".") + 1

    def add_page(self, pdf_page: int, printed_page: str | None) -> None:
        """Record that the clause has content on a page.

        Args:
            pdf_page: 1-based PDF page number.
            printed_page: Printed page number of that page, or None.
        """
        if not self.pdf_pages or self.pdf_pages[-1] != pdf_page:
            self.pdf_pages.append(pdf_page)
            self.printed_pages.append(printed_page)


@dataclass
class SpecTable:
    """One numbered table, stitched across pages.

    Attributes:
        table_id: Table number, for example "27-56" ("27-56#2" for a later separate occurrence).
        title: Title text after the number (continuation title lines joined).
        clause_id: Clause the table appears in ("" when before the first clause).
        pdf_pages: PDF pages holding parts of the table.
        printed_pages: Printed page numbers of those pages.
        rows: Cell text per row, header rows included once.
    """

    table_id: str
    title: str
    clause_id: str
    pdf_pages: list[int] = field(default_factory=list)
    printed_pages: list[str | None] = field(default_factory=list)
    rows: list[tuple[str, ...]] = field(default_factory=list)

    @property
    def width(self) -> int:
        """Return the largest number of cells in a row."""
        return max((len(row) for row in self.rows), default=0)


@dataclass
class SpecDocument:
    """Clauses and tables of one standard.

    Attributes:
        doc_id: Standard designation, for example "IEEE Std 802.11-2024".
        page_count: Number of PDF pages read.
        clauses: Clauses in document order (first occurrence of each number).
        tables: Tables in document order.
        duplicate_headings: Clause headings that repeated an earlier number (text appended to the first one).
        untitled_table_regions: Table regions that could not be attached to a titled table (kept as body text).
    """

    doc_id: str
    page_count: int
    clauses: list[Clause]
    tables: list[SpecTable]
    duplicate_headings: int = 0
    untitled_table_regions: int = 0


def _drop_repeated_header(
    existing: list[tuple[str, ...]], new_rows: tuple[tuple[str, ...], ...]
) -> list[tuple[str, ...]]:
    """Remove the leading rows of a continuation that repeat the table's first rows.

    Args:
        existing: Rows already collected for the table.
        new_rows: Rows of the continuation part.

    Returns:
        The continuation rows without the repeated header rows.
    """
    skip = 0
    while skip < len(new_rows) and skip < len(existing) and new_rows[skip] == existing[skip]:
        skip += 1
    return list(new_rows[skip:])


def detect_doc_id(header_lines: Iterable[str]) -> str | None:
    """Find the standard designation in the running headers.

    Args:
        header_lines: Running header lines of all pages.

    Returns:
        The most frequent "IEEE Std 802.11...-YYYY" designation, or None when absent.
    """
    counts = Counter(match.group(0) for line in header_lines for match in [DOC_ID.search(line)] if match)
    return counts.most_common(1)[0][0] if counts else None


class DocumentBuilder:
    """Collects page layouts in order and builds a SpecDocument.

    Usage: call add_page() for every page in order, then build().
    """

    def __init__(self) -> None:
        """Start an empty document."""
        self._clauses: dict[str, Clause] = {}
        self._tables: dict[str, SpecTable] = {}
        self._current: Clause | None = None
        self._last_table: SpecTable | None = None
        self._items_since_table = 0
        self._annex_title_open = False
        self._header_lines: list[str] = []
        self._page_count = 0
        self._duplicates = 0
        self._untitled_regions = 0

    def add_page(self, layout: PageLayout) -> None:
        """Add one page's lines and tables in reading order.

        Args:
            layout: Page layout produced by pdf_layout.read_page().
        """
        self._page_count += 1
        self._header_lines.extend(layout.header_lines)
        events: list[tuple[float, int, TextLine | TableBlock]] = [(line.top, 0, line) for line in layout.lines]
        events += [(table.top, 1, table) for table in layout.tables]
        pending_title: tuple[str, str] | None = None
        for _, _, item in sorted(events, key=lambda event: (event[0], event[1])):
            if isinstance(item, TableBlock):
                self._add_table(item, pending_title, layout)
                pending_title = None
            elif any(table.contains(item) for table in layout.tables):
                # Text inside a table's area that pdfplumber did not assign to a cell (e.g. a merged cell):
                # keep it searchable, but it must not break a page-split table's continuation.
                self._append_body(item.text, layout, structural=True)
            elif not TOC_LINE.search(item.text):
                pending_title = self._add_line(item, pending_title, layout)

    def _add_line(
        self, line: TextLine, pending_title: tuple[str, str] | None, layout: PageLayout
    ) -> tuple[str, str] | None:
        """Handle one body line: heading, annex heading, table title or plain text.

        Args:
            line: The line.
            pending_title: (table id, title) waiting for its table region, or None.
            layout: Page the line is on.

        Returns:
            The table title still waiting for its region after this line, or None.
        """
        text = line.text
        heading = CLAUSE_HEADING.match(text) if line.bold else None
        annex = ANNEX_HEADING.match(text) if line.bold else None
        if self._annex_title_open and self._current is not None:
            if ANNEX_STATUS.match(text) or (line.bold and not heading and not TABLE_TITLE.match(text)):
                self._current.title = f"{self._current.title} {text}".strip()
                return pending_title
            self._annex_title_open = False
        if annex:
            self._start_clause(annex.group(1), "", layout)
            self._annex_title_open = True
            return None
        title_match = TABLE_TITLE.match(text) if line.bold else None
        if title_match:
            self._append_body(text, layout, structural=True)
            return title_match.group(1), title_match.group(2).strip()
        if line.bold and pending_title and not heading:
            # A bold line between a table title and its table is either "(continued)" or more of the title.
            self._append_body(text, layout, structural=True)
            return pending_title if CONTINUED.match(text) else (pending_title[0], f"{pending_title[1]} {text}".strip())
        if heading:
            self._start_clause(heading.group(1), heading.group(2).strip(), layout)
            return None
        self._append_body(text, layout)
        return pending_title

    def _start_clause(self, clause_id: str, title: str, layout: PageLayout) -> None:
        """Begin a clause, or continue the first occurrence when the number repeats.

        Args:
            clause_id: Clause number from the heading.
            title: Heading title.
            layout: Page the heading is on.
        """
        clause = self._clauses.get(clause_id)
        if clause is None:
            clause = Clause(clause_id=clause_id, title=title)
            self._clauses[clause_id] = clause
        else:
            self._duplicates += 1
        clause.add_page(layout.pdf_page, layout.printed_page)
        self._current = clause
        self._items_since_table += 1

    def _append_body(self, text: str, layout: PageLayout, structural: bool = False) -> None:
        """Append a body line to the current clause (ignored before the first clause).

        Args:
            text: Line text.
            layout: Page the line is on.
            structural: True for table title / "(continued)" lines, which may sit between the parts of a
                page-split table; any other line ends the possibility of a continuation.
        """
        if not structural:
            self._items_since_table += 1
        if self._current is None:
            return
        self._current.body.append(text)
        self._current.add_page(layout.pdf_page, layout.printed_page)

    def _continues_last_table(self, block: TableBlock, layout: PageLayout, check_width: bool) -> bool:
        """Tell whether a region on this page directly continues the last table.

        Args:
            block: The region.
            layout: Page the region is on.
            check_width: Also require the same column count (used for regions without a title).

        Returns:
            True when the last table ended on the previous page and only title lines came in between
            (and, when asked, the column count matches).
        """
        table = self._last_table
        if table is None or table.pdf_pages[-1] != layout.pdf_page - 1 or self._items_since_table > 0:
            return False
        return not check_width or max((len(row) for row in block.rows), default=0) == table.width

    def _add_table(self, block: TableBlock, title: tuple[str, str] | None, layout: PageLayout) -> None:
        """Store a table region as a new table, a continuation, or (untitled, unattached) body text.

        Args:
            block: Table region of the page.
            title: (table id, title) of the nearest title line above, or None.
            layout: Page the table is on.
        """
        last = self._last_table
        if title is None:
            if last is None or not self._continues_last_table(block, layout, check_width=True):
                self._untitled_regions += 1
                for row in block.rows:
                    self._append_body(" | ".join(cell for cell in row if cell), layout)
                return
            table = last
            table.rows.extend(_drop_repeated_header(table.rows, block.rows))
        elif last is not None and last.table_id.split("#")[0] == title[0] and self._continues_last_table(
            block, layout, check_width=False
        ):
            table = last
            table.rows.extend(_drop_repeated_header(table.rows, block.rows))
        else:
            key = title[0]
            occurrence = 1
            while key in self._tables:
                occurrence += 1
                key = f"{title[0]}#{occurrence}"
            table = SpecTable(table_id=key, title=title[1],
                              clause_id=self._current.clause_id if self._current else "")
            self._tables[key] = table
            table.rows.extend(block.rows)
            self._append_body(f"[Table {key}]", layout)
        if not table.pdf_pages or table.pdf_pages[-1] != layout.pdf_page:
            table.pdf_pages.append(layout.pdf_page)
            table.printed_pages.append(layout.printed_page)
        self._last_table = table
        self._items_since_table = 0

    def build(self, doc_id: str | None = None) -> SpecDocument:
        """Return the assembled document.

        Args:
            doc_id: Designation to use; detected from the running headers when None.

        Returns:
            The SpecDocument.

        Raises:
            ValueError: When no designation is found, or no clause heading was recognised (scanned PDF or an
                unexpected layout); the caller must then keep the existing index.
        """
        resolved = doc_id or detect_doc_id(self._header_lines)
        if not resolved:
            raise ValueError(
                "Could not find 'IEEE Std 802.11...' in the page headers; pass the document id explicitly."
            )
        if not self._clauses:
            raise ValueError(
                "No clause heading was recognised. The PDF may be scanned (no text layer) or use another layout."
            )
        return SpecDocument(
            doc_id=resolved,
            page_count=self._page_count,
            clauses=list(self._clauses.values()),
            tables=list(self._tables.values()),
            duplicate_headings=self._duplicates,
            untitled_table_regions=self._untitled_regions,
        )
