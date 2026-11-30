"""Assemble page layouts into the clauses and tables of one IEEE standard.

Rules (from the 802.11-2024 / 802.11be-2024 layouts):
- A clause starts at a bold line "<number> <title>": "36.3.20.4.3 Transmitter constellation error", the
  top-level "36. Extremely high throughput ...", or an annex subclause "B.4.1 ..." / "AA.1 ...". An annex
  starts at a bold "Annex B" line, followed by "(normative)" / "(informative)" and bold title lines.
  Headings are 10-12 pt upright Arial: smaller bold text (labels inside figures, such as "1. Successful ..."), bold
  Times terms of the definitions ("2.16 GHz mask PPDU: ...") and bold italic editing instructions of an amendment
  (which can wrap to a line starting with a clause number) are body text. A bold line right below a heading (within
  1.5 line heights) continues the heading's title, even when it starts with a number ("8.64 GHz, and ...").
  A clause's body runs until the next heading. A heading repeating an earlier number with "(continued)" continues
  that clause; any other repeated number (the standard numbering two subclauses alike) is stored as a separate
  occurrence "<number>#2", "<number>#3", ...
- Table of contents lines (dot leaders followed by a page number) are skipped.
- A table belongs to the nearest "Table <id>—<title>" line above it on the same page. The same id on the next
  page right after the table is a continuation (page-split table): its rows are appended and leading rows that
  repeat the first part's header rows are dropped. A region without a title continues the previous table only
  when it opens the next page with nothing in between and has the same number of columns. Any other untitled
  region is kept as body text of the current clause (and counted), never attached to an unrelated table.
  The same table id appearing again elsewhere (for example in an amendment's editing instructions) is stored as
  a separate occurrence "<id>#2", "<id>#3", ... Table numbers are "<clause>-<n>" or, in annexes, "E-1".
  Page footnotes never break a continuation (they are kept in the clause text).
- Small-type NOTE lines and lettered table footnotes ("^(a) ...") printed right below a table (on the same page) are
  copied to the table's notes; they also stay in the clause text.
- A figure caption "Figure <id>—<title>" gets a marker line before it saying that the drawing itself was not
  extracted (only the text labels inside it are, as body lines above the caption).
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
# An amendment inserts subclauses with a letter suffix ("4.3.16a", "26.5.1.1a").
CLAUSE_HEADING = re.compile(r"^(\d+(?:\.\d+)+[a-z]?|[A-Z]{1,2}(?:\.\d+)+[a-z]?|\d+(?=\.\s))\.?\s+(\S.*)$")
ANNEX_HEADING = re.compile(r"^Annex\s+([A-Z]{1,2})$")
ANNEX_STATUS = re.compile(r"^\((?:normative|informative)\)$")
# Table and figure numbers: "27-56", "9-34a", or an annex's "E-1" / "AA-2".
CAPTION_ID = r"((?:[A-Z]{0,2}\d+(?:\.\d+)?|[A-Z]{1,2})-\d+[a-z]?)"
TABLE_TITLE = re.compile(rf"^Table\s+{CAPTION_ID}\s*[—–-]+\s*(.*)$")
FIGURE_CAPTION = re.compile(rf"^Figure\s+{CAPTION_ID}\s*[—–-]+")
# Start of the marker line put before each figure caption (left out of the search index: the caption is searchable).
FIGURE_MARKER_START = "[Figure "
NOTE_START = re.compile(r"^NOTES?\b")
# A table footnote line starts with its superscript letter, marked by pdf_layout: "^(a) This operating class ...",
# sometimes set without a space ("^(a)Refer to 17.3.2.5.").
TABLE_FOOTNOTE_START = re.compile(r"^\^\([a-z]\)")
# Change marks added by pdf_layout: structure (headings, titles, captions, NOTE starts) is recognised on the text as
# changed (deleted text dropped, inserted text kept); the stored text keeps the marks.
DELETED_TEXT = re.compile(r"\[-.*?-\]")
INSERTED_TEXT = re.compile(r"\[\+(.*?)\+\]")
# Headings and body text are 10-12 pt; notes 9 pt; footnotes 8 pt; labels inside figures 5.5-7.3 pt.
MIN_BODY_SIZE = 9.5
# A wrapped heading line follows within this many font sizes (lines 12 pt apart; consecutive headings 24 pt).
HEADING_WRAP = 1.5
CONTINUED_TITLE = re.compile(r"\(continued\)$", re.IGNORECASE)
TOC_LINE = re.compile(r"(?:\.\s*){5,}\s*\S*\d+\s*$")
DOC_ID = re.compile(r"IEEE Std 802\.11[a-z]{0,3}-\d{4}")
# The title page prints the designation alone on a line ("IEEE Std 802.11bh™-2024"); an amendment's running
# headers may name the standard it amends instead (802.11bh-2024 headers read "IEEE Std 802.11-2024").
TITLE_DOC_ID = re.compile(r"IEEE Std 802\.11[a-z]{0,3}™?-\d{4}")
TITLE_PAGES = 5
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
        notes: NOTE lines printed right below the table (copies of clause text lines).
    """

    table_id: str
    title: str
    clause_id: str
    pdf_pages: list[int] = field(default_factory=list)
    printed_pages: list[str | None] = field(default_factory=list)
    rows: list[tuple[str, ...]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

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


def without_marks(text: str) -> str:
    """Return a line as changed by an amendment: deleted "[-...-]" text dropped, inserted "[+...+]" text unwrapped.

    Args:
        text: Line text with change marks.

    Returns:
        The text without the marks (spaces left by a deletion collapsed).
    """
    return re.sub(r"\s{2,}", " ", INSERTED_TEXT.sub(r"\1", DELETED_TEXT.sub("", text))).strip()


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
        self._note_table: SpecTable | None = None
        self._items_since_table = 0
        self._open_line: tuple[str, int, float, float] | None = None
        self._restarted: str | None = None
        self._header_lines: list[str] = []
        self._title_doc_id: str | None = None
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
        if self._title_doc_id is None and self._page_count <= TITLE_PAGES:
            self._title_doc_id = next((line.text.strip().replace("™", "") for line in layout.lines
                                       if TITLE_DOC_ID.fullmatch(line.text.strip())), None)
        events: list[tuple[float, int, TextLine | TableBlock]] = [(line.top, 0, line) for line in layout.lines]
        events += [(table.top, 1, table) for table in layout.tables]
        pending_title: tuple[str, str] | None = None
        for _, _, item in sorted(events, key=lambda event: (event[0], event[1])):
            if isinstance(item, TableBlock):
                self._open_line = None
                self._add_table(item, pending_title, layout)
                pending_title = None
            elif any(table.contains(item) for table in layout.tables):
                # Text inside a table's area that pdfplumber did not assign to a cell (e.g. a merged cell):
                # keep it searchable, but it must not break a page-split table's continuation.
                self._open_line = None
                self._append_body(item.text, layout, structural=True)
            elif item.footnote:
                self._open_line = self._note_table = None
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
        plain = without_marks(text)
        heading_font = (line.bold and not line.italic and not line.serif
                        and (line.size is None or line.size >= MIN_BODY_SIZE))
        wrap = self._continues_title(line, plain, layout, heading_font)
        if wrap == "title":
            return pending_title
        if wrap:
            heading_font = False  # the second line of a table title or figure caption is never a heading
        heading = CLAUSE_HEADING.match(plain) if heading_font else None
        annex = ANNEX_HEADING.match(plain) if heading_font else None
        if annex:
            self._start_clause(annex.group(1), "", layout)
            self._open_line = ("annex", layout.pdf_page, line.top, 0.0)
            return None
        title_match = TABLE_TITLE.match(plain) if line.bold else None
        if title_match:
            self._note_table = None
            self._open_line = ("table", layout.pdf_page, line.top, line.size or 10.0)
            self._append_body(text, layout, structural=True)
            return title_match.group(1), title_match.group(2).strip()
        if line.bold and pending_title and not heading:
            # A bold line between a table title and its table is either "(continued)" or more of the title.
            self._append_body(text, layout, structural=True)
            return (pending_title if CONTINUED.match(plain)
                    else (pending_title[0], f"{pending_title[1]} {plain}".strip()))
        if heading:
            self._start_clause(heading.group(1), heading.group(2).strip(), layout)
            self._open_line = ("heading", layout.pdf_page, line.top, line.size or 10.0)
            return None
        figure = FIGURE_CAPTION.match(plain) if heading_font else None
        if figure:
            self._note_table = None
            self._open_line = ("figure", layout.pdf_page, line.top, line.size or 10.0)
            self._append_body(f"{FIGURE_MARKER_START}{figure.group(1)} on PDF page {layout.pdf_page}: "
                              "the drawing is not extracted; "
                              "text just above may be only its labels. Read the PDF page for its content.]", layout)
        self._collect_note(line, plain, layout)
        self._append_body(text, layout)
        return pending_title

    def _continues_title(self, line: TextLine, plain: str, layout: PageLayout, heading_font: bool) -> str | None:
        """Handle a line that continues a title.

        Covers the annex title lines after "Annex X" and the wrapped second line of a heading, table title or
        figure caption: a heading-font line within HEADING_WRAP line heights below the previous line on the same
        page that is not itself a table title or figure caption.

        Args:
            line: The line.
            plain: The line's text without change marks (see without_marks()).
            layout: Page the line is on.
            heading_font: True when the line is bold upright Arial in heading size.

        Returns:
            "title" when the line was appended to the current clause's title; "table" or "figure" when the line
            wraps a table title or figure caption (the caller keeps it as such, never as a heading); None otherwise.
        """
        open_line, self._open_line = self._open_line, None
        if open_line is None or self._current is None:
            return None
        kind, page, top, size = open_line
        if kind == "annex":
            # "(normative)" / "(informative)" and bold title lines up to the first heading or table title
            if ANNEX_STATUS.match(plain) or (
                    line.bold and not CLAUSE_HEADING.match(plain) and not TABLE_TITLE.match(plain)):
                self._current.title = f"{self._current.title} {plain}".strip()
                self._open_line = open_line
                return "title"
            return None
        if (not heading_font or page != layout.pdf_page or not 0 < line.top - top <= HEADING_WRAP * size
                or TABLE_TITLE.match(plain) or FIGURE_CAPTION.match(plain)):
            return None
        self._open_line = (kind, page, line.top, size)
        if kind == "heading":
            self._current.title = f"{self._current.title} {plain}".strip()
            return "title"
        return kind

    def _collect_note(self, line: TextLine, plain: str, layout: PageLayout) -> None:
        """Copy a NOTE or a lettered footnote printed right below the last table into that table's notes.

        A note starts with "NOTE" in small type (9 pt; body text is 10 pt), a table footnote with its superscript
        letter ("^(a) ..."), directly after the table on the same page; following small-type lines continue them.
        Any other line ends the collection.

        Args:
            line: Plain body line (not a heading or title); its text (with change marks) is what the notes keep.
            plain: The line's text without change marks (an inserted NOTE starts with "[+NOTE").
            layout: Page the line is on.
        """
        table = self._note_table
        if table is None:
            return
        small = line.size is not None and line.size < MIN_BODY_SIZE
        starts = NOTE_START.match(plain) or TABLE_FOOTNOTE_START.match(plain)
        if small and table.pdf_pages[-1] == layout.pdf_page and (table.notes or starts):
            table.notes.append(line.text)
        else:
            self._note_table = None

    def _start_clause(self, clause_id: str, title: str, layout: PageLayout) -> None:
        """Begin a clause, or continue one when its heading repeats.

        A repeat ending in "(continued)" continues the latest occurrence. A repeat with the same title (a PICS
        table's heading reprinted on the next page) does too, unless it lies under a number just restarted. A repeat
        with another title is a second subclause the standard numbers alike: it is stored as "<number>#2", ..., and
        so are the repeated subclause numbers below it.

        Args:
            clause_id: Clause number from the heading.
            title: Heading title.
            layout: Page the heading is on.
        """
        clause = self._clauses.get(clause_id)
        occurrence = 2
        while f"{clause_id}#{occurrence}" in self._clauses:
            occurrence += 1
        latest = self._clauses.get(f"{clause_id}#{occurrence - 1}", clause)
        under_restart = self._restarted is not None and clause_id.startswith(f"{self._restarted}.")
        if not under_restart:
            self._restarted = None
        if latest is not None and (CONTINUED_TITLE.search(title) or not under_restart and (
                latest.title == title or latest.title.startswith(f"{title} "))):
            clause = latest
        elif clause is not None:
            self._duplicates += 1
            if not under_restart:
                self._restarted = clause_id
            clause_id = f"{clause_id}#{occurrence}"
            clause = None
        if clause is None:
            clause = Clause(clause_id=clause_id, title=title)
            self._clauses[clause_id] = clause
        clause.add_page(layout.pdf_page, layout.printed_page)
        self._current = clause
        self._note_table = None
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
                    # Empty cells stay, so each value keeps its column position.
                    self._append_body(" | ".join(row) if any(row) else "", layout)
                self._note_table = None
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
        self._note_table = table
        self._items_since_table = 0

    def build(self, doc_id: str | None = None) -> SpecDocument:
        """Return the assembled document.

        Args:
            doc_id: Designation to use; when None, the one printed alone on a line of the first pages (title page),
                else the most frequent one in the running headers.

        Returns:
            The SpecDocument.

        Raises:
            ValueError: When no designation is found, or no clause heading was recognised (scanned PDF or an
                unexpected layout); the caller must then keep the existing index.
        """
        resolved = doc_id or self._title_doc_id or detect_doc_id(self._header_lines)
        if not resolved:
            raise ValueError(
                "Could not find 'IEEE Std 802.11...' on the title page or in the page headers; "
                "pass the document id explicitly."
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
