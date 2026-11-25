"""Read an IEEE standard PDF page by page into body lines, tables and the printed page number.

This is the only module that talks to pdfplumber. It removes the running header and footer
(standard name, copyright, licence watermark) by position, keeps body lines in reading order,
and returns table regions separately so that table text is not mixed into the clause body.
"""
from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pdfplumber

# Running header / footer zones as a fraction of the page height. IEEE standards put the
# standard name above ~8 % and the page number, copyright and licence watermark below ~94 %.
HEADER_ZONE = 0.085
FOOTER_ZONE = 0.94
# Horizontal gap (pt) that still joins characters into one word; pdfplumber's default (3)
# drops the space between a number and its unit in these PDFs ("-53dBm/MHz").
X_TOLERANCE = 1.5
WATERMARK = re.compile(r"Authorized licensed use limited to", re.IGNORECASE)
PRINTED_PAGE_PATTERNS = (
    re.compile(r"^(\d{1,5})$"),
    re.compile(r"^(\d{1,5})\s+Copyright"),
    re.compile(r"reserved\.\s+(\d{1,5})$"),
)


@dataclass(frozen=True)
class TextLine:
    """One body line of a page.

    Attributes:
        text: Line text as extracted.
        top: Distance from the top of the page in points.
        bold: True when the line starts with a bold font (clause, table and figure titles).
        x0: Left edge in points (None when unknown).
        x1: Right edge in points (None when unknown).
    """

    text: str
    top: float
    bold: bool
    x0: float | None = None
    x1: float | None = None


@dataclass(frozen=True)
class TableBlock:
    """One table region found on a page.

    Attributes:
        top: Top of the table region in points.
        rows: Cell text per row; empty cells are "" and wrapped cell lines are joined.
        bottom: Bottom of the table region in points (None when unknown, e.g. in synthetic tests).
        x0: Left edge of the table region in points (None when unknown).
        x1: Right edge of the table region in points (None when unknown).
    """

    top: float
    rows: tuple[tuple[str, ...], ...]
    bottom: float | None = None
    x0: float | None = None
    x1: float | None = None

    def contains(self, line: TextLine) -> bool:
        """Tell whether a text line lies entirely inside this table's region.

        Args:
            line: A body line of the same page.

        Returns:
            True only when all coordinates are known and the line is within the region (1 pt tolerance).
        """
        bottom, left, right, line_left, line_right = self.bottom, self.x0, self.x1, line.x0, line.x1
        if bottom is None or left is None or right is None or line_left is None or line_right is None:
            return False
        return self.top <= line.top <= bottom and line_left >= left - 1 and line_right <= right + 1


@dataclass(frozen=True)
class PageLayout:
    """Content of one PDF page with the running header and footer removed.

    Attributes:
        pdf_page: 1-based page number in the PDF file.
        printed_page: Page number printed in the footer, or None (front matter, unreadable).
        header_lines: Running header lines (used to identify the standard).
        lines: Body lines outside table regions, top to bottom.
        tables: Table regions, top to bottom.
    """

    pdf_page: int
    printed_page: str | None
    header_lines: tuple[str, ...]
    lines: tuple[TextLine, ...]
    tables: tuple[TableBlock, ...]


def join_cell_lines(cell: str | None) -> str:
    """Join the wrapped lines of one table cell.

    A line ending with a hyphen is joined without a space ("1024-" + "QAM" -> "1024-QAM"),
    other lines with one space. Characters are otherwise kept as extracted.

    Args:
        cell: Raw cell text from pdfplumber, or None for an empty cell.

    Returns:
        The joined cell text ("" for an empty cell).
    """
    if not cell:
        return ""
    parts = [part.strip() for part in cell.splitlines() if part.strip()]
    joined = ""
    for part in parts:
        if not joined or joined.endswith("-"):
            joined += part
        else:
            joined += " " + part
    return joined


def find_printed_page(footer_lines: list[str]) -> str | None:
    """Find the printed page number among the footer lines.

    Args:
        footer_lines: Text of the lines in the footer zone (licence watermark included).

    Returns:
        The printed page number as text, or None when no footer line carries one.
    """
    for line in footer_lines:
        if WATERMARK.search(line):
            continue
        for pattern in PRINTED_PAGE_PATTERNS:
            match = pattern.search(line.strip())
            if match:
                return match.group(1)
    return None


def _inside_any(obj: dict[str, Any], boxes: list[tuple[float, float, float, float]]) -> bool:
    """Tell whether a pdfplumber object's centre lies inside one of the boxes.

    Args:
        obj: pdfplumber character or other layout object (needs x0, x1, top, bottom).
        boxes: Table bounding boxes as (x0, top, x1, bottom).

    Returns:
        True when the object belongs to a table region.
    """
    centre_x = (obj["x0"] + obj["x1"]) / 2
    centre_y = (obj["top"] + obj["bottom"]) / 2
    return any(x0 <= centre_x <= x1 and top <= centre_y <= bottom for x0, top, x1, bottom in boxes)


def closing_lines(edges: list[dict[str, Any]], bboxes: list[tuple[float, float, float, float]]) -> list[dict[str, Any]]:
    """Return horizontal lines that close tables whose last row has no bottom border.

    A table split across pages often has no bottom rule on the first page, so pdfplumber cannot close the last
    row and leaves it outside the table. Only rules that belong to the table count: they must start inside the table
    and sit on its left or right border. When both borders continue more than 3 pt below the detected bottom and
    end at one common height, a horizontal line is added there; anything less certain is left unchanged.

    Args:
        edges: pdfplumber page edges (dicts with orientation, x0, top, bottom).
        bboxes: Detected table bounding boxes as (x0, top, x1, bottom).

    Returns:
        Line objects to pass as pdfplumber "explicit_horizontal_lines" (empty when nothing needs closing).
    """
    extra = []
    for x0, top, x1, bottom in bboxes:
        owned = [edge for edge in edges
                 if edge["orientation"] == "v" and top - 1 <= edge["top"] < bottom and edge["bottom"] > bottom + 3]
        left_ends = {round(edge["bottom"]) for edge in owned if abs(edge["x0"] - x0) <= 1.5}
        right_ends = {round(edge["bottom"]) for edge in owned if abs(edge["x0"] - x1) <= 1.5}
        common = left_ends & right_ends
        if len(common) != 1:
            continue
        line_y = max(edge["bottom"] for edge in owned if round(edge["bottom"]) in common)
        extra.append({"x0": x0, "x1": x1, "top": line_y, "bottom": line_y, "width": x1 - x0, "height": 0,
                      "orientation": "h", "object_type": "line"})
    return extra


def table_frame(edges: list[dict[str, Any]], bbox: tuple[float, float, float, float]) -> tuple[float, float]:
    """Return the horizontal extent of a table's frame, widened to its top border rule.

    pdfplumber can miss a column whose cells are merged (no inner rules), so the detected box is narrower than the
    table. The table's own top border still spans the full width. A horizontal rule on the detected top edge that
    overlaps the box may widen the frame, but only to an end where a vertical rule runs from the table's top to its
    bottom (the real outer border); a page separator or other rule without such support is ignored.

    Args:
        edges: pdfplumber page edges.
        bbox: Detected table bounding box (x0, top, x1, bottom).

    Returns:
        (x0, x1) of the frame; the detected box's extent where no supported wider border exists.
    """
    x0, top, x1, bottom = bbox
    borders = [edge["x0"] for edge in edges
               if edge["orientation"] == "v" and edge["top"] <= top + 3 and edge["bottom"] >= bottom - 3]
    top_rules = [edge for edge in edges if edge["orientation"] == "h" and abs(edge["top"] - top) <= 2
                 and edge["x0"] < x1 and edge["x1"] > x0]

    def supported(position: float) -> bool:
        """Tell whether a full-height vertical rule stands at this x position."""
        return any(abs(border - position) <= 1.5 for border in borders)

    left = min([x0, *(edge["x0"] for edge in top_rules if edge["x0"] < x0 and supported(edge["x0"]))])
    right = max([x1, *(edge["x1"] for edge in top_rules if edge["x1"] > x1 and supported(edge["x1"]))])
    return left, right


def read_page(page: Any) -> PageLayout:
    """Convert one pdfplumber page into a PageLayout.

    Args:
        page: pdfplumber Page object (depends on pdfplumber's page API).

    Returns:
        The page's body lines, tables, header lines and printed page number.
    """
    found_tables = page.find_tables()
    extra_lines = closing_lines(page.edges, [table.bbox for table in found_tables])
    if extra_lines:
        found_tables = page.find_tables({"explicit_horizontal_lines": extra_lines})
    boxes = [table.bbox for table in found_tables]
    tables = tuple(
        TableBlock(
            top=float(table.bbox[1]),
            rows=tuple(tuple(join_cell_lines(cell) for cell in row) for row in table.extract(x_tolerance=X_TOLERANCE)),
            bottom=float(table.bbox[3]),
            x0=float(frame[0]),
            x1=float(frame[1]),
        )
        for table in sorted(found_tables, key=lambda found: found.bbox[1])
        for frame in [table_frame(page.edges, table.bbox)]
    )
    outside_tables = page.filter(lambda obj: obj.get("object_type") != "char" or not _inside_any(obj, boxes))
    header_limit = page.height * HEADER_ZONE
    footer_limit = page.height * FOOTER_ZONE
    header_lines: list[str] = []
    footer_lines: list[str] = []
    body_lines: list[TextLine] = []
    for line in outside_tables.extract_text_lines(x_tolerance=X_TOLERANCE, return_chars=True):
        text = line["text"].strip()
        if not text:
            continue
        if line["top"] < header_limit:
            header_lines.append(text)
        elif line["top"] >= footer_limit:
            footer_lines.append(text)
        else:
            first_font = line["chars"][0].get("fontname", "") if line["chars"] else ""
            body_lines.append(TextLine(text=text, top=float(line["top"]), bold="Bold" in first_font,
                                       x0=float(line["x0"]), x1=float(line["x1"])))
    return PageLayout(
        pdf_page=page.page_number,
        printed_page=find_printed_page(footer_lines),
        header_lines=tuple(header_lines),
        lines=tuple(body_lines),
        tables=tables,
    )


def read_pdf(pdf_path: Path) -> Iterator[PageLayout]:
    """Yield the layout of every page of a PDF, one page at a time.

    Args:
        pdf_path: Path of the IEEE standard PDF (depends on pdfplumber to open it).

    Yields:
        PageLayout for each page, in page order.
    """
    with pdfplumber.open(pdf_path) as document:
        for page in document.pages:
            yield read_page(page)
            page.close()
