"""Read an IEEE standard PDF page by page into body lines, tables and the printed page number.

This is the only module that talks to pdfplumber. It removes the running header and footer
(standard name, copyright, licence watermark) by position, keeps body lines in reading order,
and returns table regions separately so that table text is not mixed into the clause body.
Page footnotes (below the short separator rule at the page bottom) are flagged, superscripts are kept apart
as "^(...)" ("2^(12) – 1", footnote letter "16^(a)"), and an amendment's change marks are kept as text:
struck-through text becomes "[-old-]" and underlined text "[+new+]".
"""
from __future__ import annotations

import bisect
import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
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
# Footnote text is 8 pt (its number a smaller superscript); body text is 10 pt and notes 9 pt.
FOOTNOTE_MAX_SIZE = 8.5
# The footnote separator is a short thin rule (about 36 pt) in the lower part of the page.
SEPARATOR_WIDTH = (20.0, 80.0)
THIN_RULE = 1.0
# Where a thin rule crosses a character, as a fraction of the character's height from its top: a strikethrough
# runs through the middle (about 0.53 in 802.11be-2024), an underline near the bottom (about 0.89).
STRIKE_ZONE = (0.35, 0.7)
UNDERLINE_ZONE = (0.75, 1.0)
REVISION_MARKS = {"strike": ("[-", "-]"), "underline": ("[+", "+]")}
# Superscripts (exponents, footnote references, footnote letters) are set at about 0.8 of the size of the text beside
# them and raised by about 0.4 of its size; subscripts are as small but lowered, so they are left as they are.
SUPERSCRIPT_SIZE = 0.85
SUPERSCRIPT_RAISE = 0.25
SUPERSCRIPT_MARKS = ("^(", ")")
# Characters whose tops lie within this distance (pt) of the previous one are on one line (pdfplumber's default
# y tolerance; pdfplumber chains the characters the same way when it builds text lines).
LINE_TOLERANCE = 3.0
# Large operators (summation, integral; U+F0E5 is the Symbol-font summation sign) hang below the baseline, so the
# text beside them looks raised; they are never the base of a superscript.
LARGE_OPERATORS = {"Σ", "∑", "∫", "\uf0e5"}
# Change marks are black (gray 0, RGB 0 0 0 or CMYK 0 0 0 1); hyperlinks are underlined in blue, and figures use
# white (CMYK 0 0 0 0) masking rules over their labels.
BLACK = {(0,), (0, 0, 0), (0, 0, 0, 1)}
# A rule over nothing but a dash is the dash glyph drawn as a line, not a deletion.
DASHES = set("-–—−_")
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
        size: Font size of the line's first character in points (None when unknown).
        footnote: True for a page footnote line (below the footnote separator rule).
        italic: True when the line starts with an italic font (an amendment's editing instructions).
        serif: True when the line starts with a serif (Times) font: body text, definitions and instructions;
            headings and captions are set in Arial.
    """

    text: str
    top: float
    bold: bool
    x0: float | None = None
    x1: float | None = None
    size: float | None = None
    footnote: bool = False
    italic: bool = False
    serif: bool = False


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


def footnote_start(rules: list[dict[str, Any]], lines: list[TextLine], lower_limit: float) -> float | None:
    """Find where the page footnotes start.

    IEEE pages separate footnotes from the body with a short thin rule; every line below it is small footnote text.
    The lowest such rule above the page's last body lines counts, and only when all lines below it are footnote-sized,
    so a short rule inside a figure (whose caption and the following text are larger) is not taken for it.

    Args:
        rules: pdfplumber rect and line objects of the page (x0, x1, top, bottom).
        lines: Body lines of the page, top to bottom, with their font sizes.
        lower_limit: Rules above this height (points from the top) are never a separator.

    Returns:
        The separator's height, or None when the page has no footnotes.
    """
    separators = sorted(
        (rule["top"] for rule in rules
         if rule["bottom"] - rule["top"] <= THIN_RULE and rule["top"] >= lower_limit
         and SEPARATOR_WIDTH[0] <= rule["x1"] - rule["x0"] <= SEPARATOR_WIDTH[1]),
        reverse=True,
    )
    for separator in separators:
        below = [line for line in lines if line.top > separator]
        if below and all(line.size is not None and line.size <= FOOTNOTE_MAX_SIZE for line in below):
            return float(separator)
    return None


def _is_black(rule: dict[str, Any]) -> bool:
    """Tell whether a rule is drawn in black (a rect by its fill colour, a line by its stroke colour).

    Args:
        rule: pdfplumber rect or line object.

    Returns:
        True for gray 0, RGB 0 0 0, CMYK 0 0 0 1, or no colour given (the PDF default is black).
    """
    color = rule.get("stroking_color" if rule.get("object_type") == "line" else "non_stroking_color")
    if color is None:
        return True
    values = tuple(color) if isinstance(color, (tuple, list)) else (color,)
    return values in BLACK


def _box_edge(rule: dict[str, Any], middle: float, uprights: list[dict[str, Any]]) -> bool:
    """Tell whether a horizontal rule is the top or bottom edge of a drawn box (figure block, table cell).

    Args:
        rule: Horizontal thin rule.
        middle: Height of the rule's centre line.
        uprights: Vertical thin rules of the page.

    Returns:
        True when a vertical rule crossing the rule's height stands at either of its ends.
    """
    return any(upright["top"] - 1 <= middle <= upright["bottom"] + 1
               and (abs(upright["x0"] - rule["x0"]) <= 1.5 or abs(upright["x1"] - rule["x1"]) <= 1.5)
               for upright in uprights)


def _meets_text(rule: dict[str, Any], crossed: list[dict[str, Any]], nearby: list[dict[str, Any]]) -> bool:
    """Tell whether a rule's ends meet the crossed text: at a character edge, or run on only over blank space.

    A word is often underlined together with the space before it, and a line can end in spaces; the rule may extend
    past the text by at most one character height, but never over another character of the same line.

    Args:
        rule: Thin rule.
        crossed: Visible characters whose centre lies within the rule, left to right.
        nearby: Visible characters of the rule's text line height.

    Returns:
        True when both ends meet the text this way.
    """
    reach = crossed[0]["bottom"] - crossed[0]["top"]
    left, right = crossed[0]["x0"], crossed[-1]["x1"]
    if not (-1 <= left - rule["x0"] <= reach and -1 <= rule["x1"] - right <= reach):
        return False
    same_line = [char for char in nearby if abs(char["top"] - crossed[0]["top"]) < 1 and char not in crossed]
    # glyph boxes include side bearings, so a neighbour's box may reach up to 1 pt into the rule's end
    return not any(char["x1"] > rule["x0"] + 1 and char["x0"] < left - 1
                   or char["x0"] < rule["x1"] - 1 and char["x1"] > right + 1 for char in same_line)


def _raised_beside(char: dict[str, Any], base: dict[str, Any]) -> bool:
    """Tell whether a character is set as a superscript of a larger character beside it.

    Args:
        char: Candidate character (pdfplumber object with size, top and bottom).
        base: Character next to it on the same line.

    Returns:
        True when the character is clearly smaller, its bottom clearly higher and it still overlaps the base, and
        the base is not a large operator (see LARGE_OPERATORS).
    """
    return (base["text"] not in LARGE_OPERATORS and char["size"] <= SUPERSCRIPT_SIZE * base["size"]
            and base["bottom"] - char["bottom"] >= SUPERSCRIPT_RAISE * base["size"]
            and char["bottom"] > base["top"])


def _continues_superscript(last: dict[str, Any], char: dict[str, Any]) -> bool:
    """Tell whether a character continues a superscript run ("12" of 2^12, "a, b" of a footnote reference).

    Args:
        last: Last character of the run so far.
        char: Next character of the line.

    Returns:
        True for the same size and baseline, at most a space away. Glyphs of another font (a Symbol-font
        parenthesis opening "(23+...") sit up to a quarter of the size off the baseline.
    """
    return (abs(char["size"] - last["size"]) <= 0.3
            and abs(char["bottom"] - last["bottom"]) <= max(0.5, 0.25 * last["size"])
            and -0.5 <= char["x0"] - last["x1"] <= 0.6 * last["size"])


def _starts_superscript(line: list[dict[str, Any]], index: int) -> bool:
    """Tell whether a character starts a superscript run.

    Args:
        line: Characters of one line, left to right.
        index: Position of the character in the line.

    Returns:
        True when it is raised beside the larger character touching its left; or, with nothing touching its left,
        when it is a letter, digit or opening parenthesis raised beside the larger character a space to its left
        ("Alliance ^(a)", "2 ^((13 + ...))"), or a letter or digit raised beside the larger character right after
        its own run ("^(a)Refer", "^(10) The ...").
    """
    char = line[index]
    before = line[index - 1] if index else None
    if before is not None and -0.5 <= char["x0"] - before["x1"] <= 1.5:
        return _raised_beside(char, before)
    if not char["text"].isalnum() and char["text"] != "(":
        return False
    if before is not None and char["x0"] - before["x1"] <= 0.5 * before["size"] and _raised_beside(char, before):
        return True
    if not char["text"].isalnum():
        return False  # a parenthesis left of a large summation sign is not a footnote mark
    end = index
    while end + 1 < len(line) and _continues_superscript(line[end], line[end + 1]):
        end += 1
    after = line[end + 1] if end + 1 < len(line) else None
    return (after is not None and -0.5 <= after["x0"] - line[end]["x1"] <= 0.5 * after["size"]
            and _raised_beside(char, after))


def mark_superscripts(chars: list[dict[str, Any]]) -> int:
    """Wrap superscript text in "^(...)" so that 2^12 does not read as 212 and a footnote letter stays apart.

    A superscript run starts at a character raised beside a larger character it touches on its left (an exponent,
    a footnote reference after a word or number), or, for a letter or digit with nothing touching on its left,
    beside the larger character a space to its left or right after its run (a footnote letter after a word and a
    space, the mark that starts a footnote line; an operator next to a large summation sign is not one). Following
    characters of the same size and baseline continue the run. Lines are grouped as pdfplumber groups them (each
    character within LINE_TOLERANCE of the previous one by height), so a superscript raised far above its base still
    meets it when the base line holds characters in between. Rotated text (vertical table headers) is left as it is.
    The marks are added to the characters' text in place.

    Args:
        chars: pdfplumber character objects of the page's body (modified in place: "text" gains the marks).

    Returns:
        The number of marked runs.
    """
    visible = sorted((char for char in chars
                      if char["text"].strip() and char["bottom"] > char["top"] and char.get("upright", True)),
                     key=lambda char: char["top"])
    lines: list[list[dict[str, Any]]] = []
    for char in visible:
        if lines and char["top"] - lines[-1][-1]["top"] <= LINE_TOLERANCE:
            lines[-1].append(char)
        else:
            lines.append([char])
    runs: list[list[dict[str, Any]]] = []
    for line in lines:
        line.sort(key=lambda char: char["x0"])
        run: list[dict[str, Any]] = []
        for index, char in enumerate(line):
            if run and _continues_superscript(run[-1], char):
                run.append(char)
                continue
            if run:
                runs.append(run)
                run = []
            if _starts_superscript(line, index):
                run = [char]
        if run:
            runs.append(run)
    # A Symbol-font parenthesis is larger than the text it encloses, so it can form a run of its own: leave it.
    runs = [run for run in runs if "".join(char["text"] for char in run) != "("]
    opening, closing = SUPERSCRIPT_MARKS
    for run in runs:
        run[0]["text"] = opening + run[0]["text"]
        run[-1]["text"] = run[-1]["text"] + closing
    return len(runs)


def mark_revisions(chars: list[dict[str, Any]], rules: list[dict[str, Any]]) -> int:
    """Wrap struck-through text in "[-...-]" and underlined text in "[+...+]" (an amendment's change marks).

    A thin black rule marks the characters it crosses when it runs through their middle (strikethrough) or along
    their bottom (underline) and its ends meet character edges or the space next to them. Table borders and
    fraction bars sit outside the characters' boxes or do not meet their edges; the edge of a drawn box that runs
    along a label meets a vertical rule at its end; blue hyperlink underlines and white figure masks are not black;
    and a rule over a lone dash is the dash itself, so they mark nothing. Neighbouring runs of the same kind on one
    line are merged. The marks are added to the characters' text in place, so every later extraction (lines and
    table cells) carries them.

    Args:
        chars: pdfplumber character objects of the page (modified in place: "text" gains the marks).
        rules: pdfplumber rect and line objects of the page.

    Returns:
        The number of marked runs.
    """
    visible = sorted((char for char in chars if char["text"].strip() and char["bottom"] > char["top"]),
                     key=lambda char: char["top"])
    tops = [char["top"] for char in visible]
    tallest = max((char["bottom"] - char["top"] for char in visible), default=0.0)
    uprights = [rule for rule in rules if rule["x1"] - rule["x0"] <= 1.5 and rule["bottom"] - rule["top"] > 2]
    runs: list[tuple[str, list[dict[str, Any]]]] = []
    for rule in rules:
        if rule["bottom"] - rule["top"] > THIN_RULE or rule["x1"] - rule["x0"] < 2 or not _is_black(rule):
            continue
        middle = (rule["top"] + rule["bottom"]) / 2
        if _box_edge(rule, middle, uprights):
            continue
        nearby = visible[bisect.bisect_left(tops, middle - tallest):bisect.bisect_left(tops, middle)]
        crossed = sorted((char for char in nearby
                          if rule["x0"] - 0.5 <= (char["x0"] + char["x1"]) / 2 <= rule["x1"] + 0.5
                          and middle <= char["bottom"]),
                         key=lambda char: char["x0"])
        if not crossed or all(char["text"] in DASHES for char in crossed):
            continue
        if not _meets_text(rule, crossed, nearby):
            continue
        ratios = sorted((middle - char["top"]) / (char["bottom"] - char["top"]) for char in crossed)
        ratio = ratios[len(ratios) // 2]
        kind = ("strike" if STRIKE_ZONE[0] <= ratio <= STRIKE_ZONE[1]
                else "underline" if UNDERLINE_ZONE[0] <= ratio <= UNDERLINE_ZONE[1] else None)
        if kind and not any(kind == known and crossed[0] is chars_known[0] for known, chars_known in runs):
            runs.append((kind, crossed))  # the same rule drawn twice marks once
    merged: list[tuple[str, list[dict[str, Any]]]] = []
    for kind, crossed in sorted(runs, key=lambda run: (round(run[1][0]["top"]), run[1][0]["x0"])):
        if merged and merged[-1][0] == kind:
            last_char = merged[-1][1][-1]
            if abs(last_char["top"] - crossed[0]["top"]) < 1 and -0.5 <= crossed[0]["x0"] - last_char["x1"] <= 3:
                merged[-1][1].extend(crossed)
                continue
        merged.append((kind, list(crossed)))
    for kind, crossed in merged:
        opening, closing = REVISION_MARKS[kind]
        crossed[0]["text"] = opening + crossed[0]["text"]
        crossed[-1]["text"] = crossed[-1]["text"] + closing
    return len(merged)


def read_page(page: Any) -> PageLayout:
    """Convert one pdfplumber page into a PageLayout.

    Args:
        page: pdfplumber Page object (depends on pdfplumber's page API). Its body characters gain the superscript
            and change marks (see mark_superscripts() and mark_revisions()).

    Returns:
        The page's body lines, tables, header lines and printed page number.
    """
    rules = list(page.rects) + list(page.lines)
    header_limit = page.height * HEADER_ZONE
    footer_limit = page.height * FOOTER_ZONE
    # Only the body: the footer's page number overlaps the licence watermark, which is set in another size.
    mark_superscripts([char for char in page.chars if header_limit <= char["top"] < footer_limit])
    # Change marks are drawn as thin filled rectangles; stroked line objects are drawing lines (figures, equations)
    # that can run along a label, so they never mark text.
    mark_revisions(page.chars, list(page.rects))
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
            first = line["chars"][0] if line["chars"] else {}
            font = first.get("fontname", "")
            body_lines.append(TextLine(text=text, top=float(line["top"]), bold="Bold" in font,
                                       x0=float(line["x0"]), x1=float(line["x1"]),
                                       size=float(first["size"]) if "size" in first else None,
                                       italic="Italic" in font or "Oblique" in font, serif="Times" in font))
    outside_rules = [rule for rule in rules if not _inside_any(rule, boxes)]
    separator = footnote_start(outside_rules, body_lines, page.height / 2)
    if separator is not None:
        body_lines = [replace(line, footnote=True) if line.top > separator else line for line in body_lines]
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
