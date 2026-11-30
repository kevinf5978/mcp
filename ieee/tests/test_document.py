"""Tests for clause and table assembly (document.py) with synthetic layouts."""
from __future__ import annotations

from typing import Any

import pytest

from ieee80211_spec.document import DocumentBuilder, SpecDocument, detect_doc_id
from ieee80211_spec.pdf_layout import (
    PageLayout,
    TextLine,
    closing_lines,
    find_printed_page,
    footnote_start,
    join_cell_lines,
    mark_revisions,
    mark_superscripts,
    table_frame,
)
from tests.conftest import make_page

HEADER_ROW = ["Kind", "Rate", "Limit (dB)"]


def build(*pages: PageLayout) -> SpecDocument:
    """Feed pages to a DocumentBuilder and return the built document.

    Args:
        pages: Synthetic page layouts in order.

    Returns:
        The built document (designation from the synthetic header).
    """
    builder = DocumentBuilder()
    for page in pages:
        builder.add_page(page)
    return builder.build()


def test_headings_split_clauses_and_record_pages() -> None:
    """Bold numbered lines start clauses; body lines and pages are attributed to the current clause."""
    document = build(
        make_page(10, [(70, "9. Alpha clause", True), (90, "9.1 First part", True), (110, "body one", False)]),
        make_page(11, [(70, "body two", False), (90, "9.1.1 Detail", True), (110, "body three", False)]),
    )
    assert [clause.clause_id for clause in document.clauses] == ["9", "9.1", "9.1.1"]
    first_part = document.clauses[1]
    assert first_part.title == "First part"
    assert first_part.body == ["body one", "body two"]
    assert first_part.pdf_pages == [10, 11]
    assert first_part.printed_pages == ["9", "10"]
    assert document.clauses[2].level == 3


def test_bold_text_without_clause_number_format_is_body() -> None:
    """A bold line starting with a bare number but no period (e.g. a bandwidth) is not a heading."""
    document = build(make_page(5, [(70, "9.2 Masks", True), (90, "320 MHz duplicate case", True)]))
    assert [clause.clause_id for clause in document.clauses] == ["9.2"]
    assert document.clauses[0].body == ["320 MHz duplicate case"]


def test_annex_heading_and_toc_lines() -> None:
    """Annex subclauses are headings; table-of-contents lines with dot leaders are skipped."""
    document = build(
        make_page(2, [(70, "9.1 Listed in contents ............ 12", False)]),
        make_page(20, [(70, "B.4.1 Annex part", True), (90, "annex body", False)]),
    )
    assert [clause.clause_id for clause in document.clauses] == ["B.4.1"]
    assert document.clauses[0].body == ["annex body"]


def test_table_title_body_marker_and_multiline_title() -> None:
    """A table takes the nearest title above it; title continuation lines are joined, "(continued)" ignored."""
    document = build(
        make_page(
            30,
            [(70, "9.3 Limits", True), (100, "Table 9-7—Allowed values versus", True), (112, "rate and kind", True)],
            tables=[(130, [HEADER_ROW, ["A", "1/2", "–5"]])],
        )
    )
    table = document.tables[0]
    assert table.table_id == "9-7"
    assert table.title == "Allowed values versus rate and kind"
    assert table.clause_id == "9.3"
    assert "[Table 9-7]" in document.clauses[0].body


def test_page_split_table_with_repeated_header_is_stitched() -> None:
    """A continuation with the same title drops the repeated header row and appends the rest."""
    document = build(
        make_page(40, [(70, "9.4 Limits", True), (100, "Table 9-8—Values", True)],
                  tables=[(120, [HEADER_ROW, ["A", "1/2", "–5"]])]),
        make_page(41, [(70, "Table 9-8—Values", True), (82, "(continued)", True)],
                  tables=[(100, [HEADER_ROW, ["B", "3/4", "–8"]])]),
    )
    assert len(document.tables) == 1
    table = document.tables[0]
    assert table.title == "Values"
    assert table.rows == [tuple(HEADER_ROW), ("A", "1/2", "–5"), ("B", "3/4", "–8")]
    assert table.pdf_pages == [40, 41]


def test_continuation_without_header_or_title() -> None:
    """A continuation without header rows, and a table region without any title, both extend the last table."""
    document = build(
        make_page(50, [(70, "9.5 Limits", True), (100, "Table 9-9—Values", True)],
                  tables=[(120, [HEADER_ROW, ["A", "1/2", "–5"]])]),
        make_page(51, [(70, "Table 9-9—Values", True)], tables=[(100, [["B", "3/4", "–8"]])]),
        make_page(52, [], tables=[(70, [["C", "5/6", "–9"]])]),
    )
    assert [row[0] for row in document.tables[0].rows] == ["Kind", "A", "B", "C"]
    assert document.tables[0].pdf_pages == [50, 51, 52]


def test_repeated_clause_number_is_a_separate_occurrence() -> None:
    """A number the standard uses twice is stored as "<number>#2"; a "(continued)" repeat continues the clause."""
    document = build(
        make_page(60, [(70, "9.6 Trigger request", True), (90, "first", False), (110, "9.6 Abort request", True),
                       (130, "second", False)]),
        make_page(61, [(70, "9.6 Abort request (continued)", True), (90, "third", False)]),
    )
    assert [(clause.clause_id, clause.title) for clause in document.clauses] == [
        ("9.6", "Trigger request"), ("9.6#2", "Abort request")]
    assert document.clauses[0].body == ["first"]
    assert document.clauses[1].body == ["second", "third"]
    assert document.duplicate_headings == 1


def test_doc_id_detection_and_error() -> None:
    """The designation comes from the running headers; without one, build() asks for it."""
    assert detect_doc_id(["IEEE Std 802.11be-2024", "IEEE Std 802.11be-2024", "Part 11"]) == "IEEE Std 802.11be-2024"
    builder = DocumentBuilder()
    builder.add_page(make_page(1, [(70, "9.1 Part", True)], header="no designation"))
    with pytest.raises(ValueError, match="document id"):
        builder.build()
    assert builder.build("IEEE Std 802.11-2024").doc_id == "IEEE Std 802.11-2024"


def test_title_page_designation_wins_over_headers() -> None:
    """An amendment whose running headers name the base standard (as 802.11bh-2024 does) takes the designation printed
    alone on its title page, without the trademark sign; "(Amendment to ...)" lines and later pages do not count."""
    builder = DocumentBuilder()
    builder.add_page(make_page(1, [(70, "SDRADNATS", False)], header=""))
    builder.add_page(make_page(2, [(70, "IEEE Std 802.11zz™-2030", True),
                                   (90, "(Amendment to IEEE Std 802.11™-2028)", False)], header=""))
    for page in range(3, 8):
        builder.add_page(make_page(page, [(70, f"9.{page} Part", True)], header="IEEE Std 802.11-2028"))
    assert builder.build().doc_id == "IEEE Std 802.11zz-2030"

    late = DocumentBuilder()
    for page in range(1, 7):
        late.add_page(make_page(page, [(70, f"9.{page} Part", True)], header="IEEE Std 802.11-2028"))
    late.add_page(make_page(7, [(70, "IEEE Std 802.11zz™-2030", False)], header="IEEE Std 802.11-2028"))
    assert late.build().doc_id == "IEEE Std 802.11-2028"

    base = DocumentBuilder()
    base.add_page(make_page(1, [(70, "IEEE Std 802.11™-2028", True)], header=""))
    base.add_page(make_page(2, [(70, "9.1 Part", True)], header="IEEE Std 802.11-2028"))
    assert base.build().doc_id == "IEEE Std 802.11-2028"


@pytest.mark.parametrize(
    ("cell", "expected"),
    [(None, ""), ("", ""), ("1024-\nQAM", "1024-QAM"), ("Relative\nconstellation", "Relative constellation")],
)
def test_join_cell_lines(cell: str | None, expected: str) -> None:
    """Wrapped cell lines are joined, without a space after a trailing hyphen."""
    assert join_cell_lines(cell) == expected


@pytest.mark.parametrize(
    ("footer", "expected"),
    [
        (["864", "Copyright © 2025 IEEE. All rights reserved."], "864"),
        (["211 Copyright © 2013 IEEE. All rights reserved."], "211"),
        (["Copyright © 2013 IEEE. All rights reserved. 212"], "212"),
        (["Authorized licensed use limited to: X. Downloaded on November 25,2026 at 05:36:20 UTC"], None),
        (["iv"], None),
    ],
)
def test_find_printed_page(footer: list[str], expected: str | None) -> None:
    """The printed page number is read from the footer; the licence watermark is ignored."""
    assert find_printed_page(footer) == expected


def test_annex_root_and_two_letter_annex_end_the_previous_clause() -> None:
    """"Annex B" + "(normative)" + bold title starts clause "B"; "AA.1" is a heading; nothing leaks backwards."""
    document = build(
        make_page(70, [(70, "36.6 Last clause", True), (90, "last body", False)]),
        make_page(71, [(70, "Annex B", True), (100, "(normative)", False), (120, "Conformance statement", True),
                       (132, "proforma", True), (150, "annex intro", False), (170, "B.1 Scope", True)]),
        make_page(72, [(70, "Annex AA", True), (100, "(informative)", False), (120, "Examples", True),
                       (150, "AA.1 Introduction", True), (170, "example body", False)]),
    )
    clauses = {clause.clause_id: clause for clause in document.clauses}
    assert clauses["36.6"].body == ["last body"]
    assert clauses["B"].title == "(normative) Conformance statement proforma"
    assert clauses["B"].body == ["annex intro"]
    assert clauses["B"].level == 1
    assert clauses["AA"].title == "(informative) Examples"
    assert clauses["AA.1"].body == ["example body"]


def test_untitled_region_is_not_attached_to_an_unrelated_table() -> None:
    """Untitled regions after a gap page, after body text, or with another width stay in the clause body."""
    document = build(
        make_page(80, [(70, "9.7 Limits", True), (100, "Table 9-10—Values", True)],
                  tables=[(120, [HEADER_ROW, ["A", "1/2", "–5"]])]),
        make_page(82, [(70, "9.8 Other clause", True)], tables=[(100, [["x", "y", "z"]])]),
        make_page(83, [], tables=[(70, [["only", "two"]])]),
        make_page(84, [(70, "some text", False)], tables=[(100, [["p", "q", "r"]])]),
    )
    assert len(document.tables) == 1
    assert document.tables[0].pdf_pages == [80]
    assert len(document.tables[0].rows) == 2
    assert document.untitled_table_regions == 3
    other = document.clauses[1]
    assert other.clause_id == "9.8"
    assert "x | y | z" in other.body and "only | two" in other.body and "p | q | r" in other.body


def test_same_table_id_elsewhere_is_a_separate_occurrence() -> None:
    """The same table id after body text (e.g. an amendment editing instruction) is stored as "<id>#2"."""
    document = build(
        make_page(90, [(70, "9.9 Limits", True), (100, "Table 9-11—Values", True)],
                  tables=[(120, [HEADER_ROW, ["A", "1/2", "–5"]])]),
        make_page(91, [(70, "Change Table 9-11 as follows:", False), (90, "Table 9-11—Values", True)],
                  tables=[(110, [HEADER_ROW, ["A", "1/2", "–6"]])]),
    )
    assert [table.table_id for table in document.tables] == ["9-11", "9-11#2"]
    assert document.tables[1].rows[1] == ("A", "1/2", "–6")


def test_no_clause_heading_is_an_error() -> None:
    """A PDF without any recognised heading (scanned or another layout) must not replace an index entry."""
    builder = DocumentBuilder()
    builder.add_page(make_page(1, [(70, "plain text only", False)]))
    with pytest.raises(ValueError, match="No clause heading"):
        builder.build()


def test_adjacent_page_region_with_other_width_is_not_attached() -> None:
    """An untitled region opening the next page but with another column count stays in the body."""
    document = build(
        make_page(100, [(70, "9.10 Limits", True), (100, "Table 9-12—Values", True)],
                  tables=[(120, [HEADER_ROW, ["A", "1/2", "–5"]])]),
        make_page(101, [], tables=[(70, [["only", "two"]])]),
    )
    assert len(document.tables[0].rows) == 2
    assert document.untitled_table_regions == 1


def test_adjacent_page_region_after_body_text_is_not_attached() -> None:
    """An untitled region on the next page after some body text stays in the body, even with the same width."""
    document = build(
        make_page(110, [(70, "9.11 Limits", True), (100, "Table 9-13—Values", True)],
                  tables=[(120, [HEADER_ROW, ["A", "1/2", "–5"]])]),
        make_page(111, [(70, "a paragraph", False)], tables=[(100, [["p", "q", "r"]])]),
    )
    assert len(document.tables[0].rows) == 2
    assert document.untitled_table_regions == 1
    assert document.clauses[0].body[-1] == "p | q | r"


def test_text_inside_a_table_area_does_not_break_the_continuation() -> None:
    """A merged-cell line inside the table's box stays searchable and the next page still continues the table."""
    document = build(
        make_page(120, [(70, "9.12 Fields", True, 100, 300), (100, "Table 9-14—Fields", True, 100, 300),
                        (130, "Two parts", True, 110, 160)],
                  tables=[(120, [HEADER_ROW, ["A", "1/2", "–5"]], 700, 100, 500)]),
        make_page(121, [(70, "Table 9-14—Fields (continued)", True, 100, 300)],
                  tables=[(90, [HEADER_ROW, ["B", "3/4", "–8"]], 300, 100, 500)]),
    )
    assert [table.table_id for table in document.tables] == ["9-14"]
    assert [row[0] for row in document.tables[0].rows] == ["Kind", "A", "B"]
    assert "Two parts" in document.clauses[0].body


def test_text_beside_a_table_is_still_parsed() -> None:
    """A heading or body line at the table's height but outside its box is handled normally."""
    document = build(
        make_page(130, [(70, "9.13 Left", True, 50, 200), (100, "Table 9-15—Values", True, 50, 200),
                        (400, "9.14 Right column clause", True, 320, 560)],
                  tables=[(120, [HEADER_ROW, ["A", "1/2", "–5"]], 700, 50, 300)]),
        make_page(131, [(70, "Table 9-15—Values", True, 50, 200)],
                  tables=[(90, [HEADER_ROW, ["B", "3/4", "–8"]], 300, 50, 300)]),
        make_page(132, [(70, "side text", False, 320, 560)], tables=[(90, [["p", "q", "r"]], 300, 50, 300)]),
    )
    assert [clause.clause_id for clause in document.clauses] == ["9.13", "9.14"]
    assert [table.table_id for table in document.tables] == ["9-15", "9-15#2"]
    assert document.untitled_table_regions == 1


def test_lines_with_unknown_position_never_count_as_inside() -> None:
    """Without coordinates a line is never treated as part of a table."""
    document = build(
        make_page(140, [(70, "9.16 Fields", True), (100, "Table 9-16—Fields", True), (130, "9.17 Next", True)],
                  tables=[(120, [HEADER_ROW], 700, 50, 300)]),
    )
    assert [clause.clause_id for clause in document.clauses] == ["9.16", "9.17"]


def test_closing_lines_only_trusts_the_tables_own_borders() -> None:
    """Both borders ending at one height close the table; foreign or one-sided rules change nothing."""
    own = [
        {"orientation": "v", "x0": 113.0, "top": 202.0, "bottom": 350.0},
        {"orientation": "v", "x0": 300.0, "top": 250.0, "bottom": 350.0},
        {"orientation": "v", "x0": 499.0, "top": 202.0, "bottom": 350.0},
    ]
    foreign = [{"orientation": "v", "x0": 300.0, "top": 20.0, "bottom": 700.0},
               {"orientation": "v", "x0": 499.5, "top": 10.0, "bottom": 760.0}]
    lines = closing_lines(own + foreign, [(113.0, 201.0, 499.0, 300.0)])
    assert len(lines) == 1
    assert (lines[0]["top"], lines[0]["x0"], lines[0]["x1"], lines[0]["orientation"]) == (350.0, 113.0, 499.0, "h")
    assert not closing_lines(own + foreign, [(113.0, 201.0, 499.0, 350.0)])
    assert not closing_lines(own[:2] + foreign, [(113.0, 201.0, 499.0, 300.0)])
    uneven = own[:2] + [{"orientation": "v", "x0": 499.0, "top": 202.0, "bottom": 330.0}]
    assert not closing_lines(uneven, [(113.0, 201.0, 499.0, 300.0)])


def test_table_frame_widens_only_to_a_supported_border() -> None:
    """The frame widens to the top border only where a full-height vertical rule exists."""
    edges = [
        {"orientation": "h", "x0": 88.0, "x1": 524.0, "top": 83.0, "bottom": 83.0},
        {"orientation": "v", "x0": 88.0, "x1": 88.0, "top": 85.0, "bottom": 434.0},
        {"orientation": "h", "x0": 40.0, "x1": 570.0, "top": 85.0, "bottom": 85.0},
    ]
    assert table_frame(edges, (149.0, 84.0, 524.0, 434.0)) == (88.0, 524.0)
    assert table_frame(edges[2:], (149.0, 84.0, 524.0, 434.0)) == (149.0, 524.0)
    assert table_frame([], (149.0, 84.0, 524.0, 434.0)) == (149.0, 524.0)


def test_page_separator_does_not_swallow_a_side_heading() -> None:
    """A separator rule at the table's top must not widen the frame over a heading beside the table."""
    edges = [
        {"orientation": "h", "x0": 50.0, "x1": 300.0, "top": 120.0, "bottom": 120.0},
        {"orientation": "h", "x0": 40.0, "x1": 570.0, "top": 118.0, "bottom": 118.0},
        {"orientation": "v", "x0": 50.0, "x1": 50.0, "top": 120.0, "bottom": 700.0},
        {"orientation": "v", "x0": 300.0, "x1": 300.0, "top": 120.0, "bottom": 700.0},
    ]
    left, right = table_frame(edges, (50.0, 120.0, 300.0, 700.0))
    document = build(
        make_page(150, [(70, "9.18 Left", True, 50, 200), (100, "Table 9-17—Values", True, 50, 200),
                        (400, "9.19 Right column", True, 320, 560)],
                  tables=[(120, [HEADER_ROW, ["A", "1/2", "–5"]], 700, left, right)]),
        make_page(151, [(70, "Table 9-17—Values", True, 50, 200)],
                  tables=[(90, [HEADER_ROW, ["B", "3/4", "–8"]], 300, left, right)]),
    )
    assert (left, right) == (50.0, 300.0)
    assert [clause.clause_id for clause in document.clauses] == ["9.18", "9.19"]
    assert [table.table_id for table in document.tables] == ["9-17", "9-17#2"]


def test_same_height_side_text_blocks_an_untitled_continuation() -> None:
    """Body text beside the table at the table's height still counts as content between the table parts."""
    document = build(
        make_page(160, [(70, "9.20 Limits", True, 50, 200), (80, "Table 9-18—Values", True, 50, 200),
                        (150, "side note", False, 320, 560)],
                  tables=[(90, [HEADER_ROW, ["A", "1/2", "–5"]], 700, 50, 300)]),
        make_page(161, [], tables=[(70, [["p", "q", "r"]], 200, 50, 300)]),
    )
    assert len(document.tables[0].rows) == 2
    assert document.untitled_table_regions == 1


def test_small_bold_figure_labels_are_not_headings() -> None:
    """Bold figure labels (5.5-7.3 pt, e.g. "1. Successful ...") stay body text; 10-12 pt headings still count."""
    document = build(
        make_page(170, [TextLine("9.21 States", 70, True, size=10.0),
                        TextLine("1. Successful association", 100, True, size=6.9),
                        TextLine("2. Fast transition", 110, True, size=7.3),
                        TextLine("10. Next clause", 200, True, size=12.0)]),
    )
    assert [clause.clause_id for clause in document.clauses] == ["9.21", "10"]
    assert document.clauses[0].body == ["1. Successful association", "2. Fast transition"]


def test_annex_table_number_and_empty_cells() -> None:
    """Annex tables ("Table E-1") are tables; an untitled region keeps empty cells in their columns."""
    document = build(
        make_page(180, [(70, "E.1 Classes", True), (100, "Table E-1—Classes in a region", True)],
                  tables=[(120, [["Class", "Start", "Limit"], ["3", "", "Nomadic"]])]),
        make_page(190, [(70, "E.2 Other", True), (90, "body", False)], tables=[(120, [["7", "", "x"], ["", "", ""]])]),
    )
    assert [table.table_id for table in document.tables] == ["E-1"]
    assert document.tables[0].rows[1] == ("3", "", "Nomadic")
    assert document.clauses[1].body[-2:] == ["7 |  | x", ""]


def test_page_footnote_does_not_break_a_continuation() -> None:
    """A footnote below the first part of a split table is kept as text and the next page still continues it."""
    document = build(
        make_page(200, [(70, "9.22 Rates", True), (100, "Table 9-19—Rates", True),
                        TextLine("9 For example, a footnote", 706, False, size=6.4, footnote=True)],
                  tables=[(120, [HEADER_ROW, ["A", "1/2", "–5"]], 690)]),
        make_page(201, [(70, "Table 9-19—Rates (continued)", True)], tables=[(90, [HEADER_ROW, ["B", "3/4", "–8"]])]),
    )
    assert [table.table_id for table in document.tables] == ["9-19"]
    assert [row[0] for row in document.tables[0].rows] == ["Kind", "A", "B"]
    assert "9 For example, a footnote" in document.clauses[0].body


def test_notes_right_below_a_table_are_copied_to_it() -> None:
    """Small-type NOTE lines directly below a table become its notes; later or larger text does not."""
    document = build(
        make_page(210, [(70, "9.23 Rates", True), (100, "Table 9-20—Rates", True),
                        TextLine("NOTE 1—The selection is not", 300, False, size=9.0),
                        TextLine("influenced by DCM.", 310, False, size=9.0),
                        TextLine("Body text after the note.", 330, False, size=10.0),
                        TextLine("NOTE—A later clause note.", 350, False, size=9.0),
                        (380, "Table 9-21—Other", True)],
                  tables=[(120, [HEADER_ROW], 290), (400, [HEADER_ROW], 500)]),
        make_page(211, [TextLine("NOTE—On the next page.", 70, False, size=9.0)]),
    )
    first, second = document.tables
    assert first.notes == ["NOTE 1—The selection is not", "influenced by DCM."]
    assert not second.notes
    assert "influenced by DCM." in document.clauses[0].body


def test_figure_caption_gets_a_drawing_marker() -> None:
    """A figure caption is preceded by a marker naming the figure and its PDF page."""
    document = build(
        make_page(220, [TextLine("9.24 Masks", 70, True, size=10.0), TextLine("–20 dBr", 200, False, size=7.0),
                        TextLine("Figure 9-5—Example mask", 400, True, size=10.0)]),
    )
    body = document.clauses[0].body
    assert body[0] == "–20 dBr"
    assert body[1].startswith("[Figure 9-5 on PDF page 220: the drawing is not extracted")
    assert body[2] == "Figure 9-5—Example mask"


def make_chars(text: str, x0: float, top: float, width: float = 4.5, height: float = 9.0) -> list[dict[str, Any]]:
    """Build pdfplumber-like character objects for one word.

    Args:
        text: Characters of the word.
        x0: Left edge of the first character.
        top: Top of the characters.
        width: Width of each character.
        height: Height of each character.

    Returns:
        One dict per character with text, x0, x1, top and bottom.
    """
    return [{"text": letter, "x0": x0 + index * width, "x1": x0 + (index + 1) * width, "top": top,
             "bottom": top + height} for index, letter in enumerate(text)]


def rule(x0: float, x1: float, top: float, thickness: float = 0.42) -> dict[str, float]:
    """Build a thin horizontal rule object (x0, x1, top, bottom)."""
    return {"x0": x0, "x1": x1, "top": top, "bottom": top + thickness}


def test_strikethrough_and_underline_become_change_marks() -> None:
    """A rule through the middle marks deleted text, one along the bottom inserted text (geometry of an amendment)."""
    chars = make_chars("137138", 102.8, 360.0) + make_chars("–179", 129.8, 360.0)
    marks = mark_revisions(chars, [rule(102.8, 116.3, 364.5), rule(116.3, 129.8, 367.8), rule(116.3, 129.8, 367.8)])
    assert marks == 2
    assert "".join(char["text"] for char in chars) == "[-137-][+138+]–179"


def test_borders_and_misaligned_rules_mark_nothing() -> None:
    """Table borders below the text, rules not meeting character edges and thick bars leave the text unchanged."""
    chars = make_chars("5.950", 200.0, 100.0)
    rules = [rule(195.0, 230.0, 111.0), rule(190.0, 240.0, 104.5), rule(200.0, 222.5, 104.5, thickness=3.0),
             rule(200.0, 222.5, 100.5)]
    assert mark_revisions(chars, rules) == 0
    assert "".join(char["text"] for char in chars) == "5.950"


def test_footnote_separator_needs_small_text_below() -> None:
    """The short rule above footnote-sized text starts the footnotes; a rule above larger text or high up does not."""
    body = TextLine("Body text", 650, False, size=10.0)
    footnote = [TextLine("9 For example", 706, False, size=6.4), TextLine("continued", 715, False, size=8.0)]
    separator = rule(91.0, 127.3, 701.8)
    assert footnote_start([separator], [body, *footnote], 396.0) == pytest.approx(701.8)
    assert footnote_start([separator], [body, *footnote, TextLine("Caption", 720, True, size=10.0)], 396.0) is None
    assert footnote_start([rule(91.0, 127.3, 300.0)], [TextLine("small", 310, False, size=7.0)], 396.0) is None
    assert footnote_start([rule(91.0, 400.0, 701.8)], [body, *footnote], 396.0) is None


def test_wrapped_italic_instruction_is_not_a_heading() -> None:
    """An amendment instruction (bold italic) wrapping to a line that starts with a clause number stays body text."""
    document = build(
        make_page(230, [TextLine("9.25 Frames", 70, True, size=10.0),
                        TextLine("Change the subclause number from 9.25.4 to", 100, True, size=11.0, italic=True),
                        TextLine("9.25.5 as follows:", 113, True, size=11.0, italic=True)]),
        make_page(231, [TextLine("9.25.5 Moved frame format", 70, True, size=10.0)]),
    )
    assert [clause.clause_id for clause in document.clauses] == ["9.25", "9.25.5"]
    assert document.clauses[1].pdf_pages == [231]
    assert document.duplicate_headings == 0


def test_coloured_rules_and_lone_dashes_mark_nothing() -> None:
    """Blue hyperlink underlines, white figure masks and a rule drawn over a dash are not change marks."""
    link = make_chars("http", 100.0, 200.0)
    blue = dict(rule(100.0, 118.0, 207.8), object_type="rect", non_stroking_color=(0.0, 0.0, 1.0))
    label = make_chars("t2", 200.0, 200.0)
    white = dict(rule(200.0, 209.0, 207.8), object_type="rect", non_stroking_color=(0.0, 0.0, 0.0, 0.0))
    dash = make_chars("2–255", 300.0, 200.0)
    over_dash = dict(rule(304.5, 309.0, 204.5), object_type="rect", non_stroking_color=(0.0,))
    black_line = dict(rule(100.0, 118.0, 207.8), object_type="line", stroking_color=(0.0, 0.0, 0.0, 1.0))
    assert mark_revisions(link + label + dash, [blue, white, over_dash]) == 0
    assert "".join(char["text"] for char in link + label + dash) == "httpt22–255"
    assert mark_revisions(link, [black_line]) == 1
    assert "".join(char["text"] for char in link) == "[+http+]"


def test_serif_definition_terms_and_wrapped_headings() -> None:
    """Bold Times definition terms are body text; a bold line right below a heading continues its title."""
    document = build(
        make_page(240, [TextLine("3.2 Definitions", 70, True, size=11.0),
                        TextLine("2.16 GHz mask PPDU: a defined term.", 100, True, size=10.0, serif=True),
                        TextLine("9.26.3 Duplicate transmission over a 2.16 GHz, 4.32 GHz,", 185, True, size=10.0),
                        TextLine("8.64 GHz, and 4.32+4.32 GHz channel", 197, True, size=10.0),
                        TextLine("9.26.3.1 General", 221, True, size=10.0), (245, "body", False)]),
    )
    assert [clause.clause_id for clause in document.clauses] == ["3.2", "9.26.3", "9.26.3.1"]
    assert document.clauses[1].title.endswith("4.32 GHz, 8.64 GHz, and 4.32+4.32 GHz channel")
    assert document.clauses[0].body == ["2.16 GHz mask PPDU: a defined term."]
    assert document.clauses[2].body == ["body"]


def test_wrapped_caption_line_and_reprinted_heading() -> None:
    """A figure caption's second line starting with a number is not a heading; a reprinted heading continues."""
    document = build(
        make_page(250, [TextLine("B.4.14 Channel access features", 70, True, size=11.0),
                        TextLine("Figure 9-6—Structure over a", 300, True, size=10.0),
                        TextLine("2.16 GHz or 2.16+2.16 GHz channel", 312, True, size=10.0)]),
        make_page(251, [TextLine("B.4.14 Channel access features", 70, True, size=11.0), (95, "more rows", False),
                        TextLine("9.27 Abort request", 120, True, size=10.0),
                        TextLine("9.27.1 Function", 150, True, size=10.0)]),
        make_page(252, [TextLine("9.27 Trigger request", 70, True, size=10.0),
                        TextLine("9.27.1 Function", 100, True, size=10.0), (125, "second function", False),
                        TextLine("9.28 Next", 150, True, size=10.0)]),
    )
    ids = [clause.clause_id for clause in document.clauses]
    assert ids == ["B.4.14", "9.27", "9.27.1", "9.27#2", "9.27.1#2", "9.28"]
    assert document.clauses[0].body[1:3] == ["Figure 9-6—Structure over a", "2.16 GHz or 2.16+2.16 GHz channel"]
    assert "more rows" in document.clauses[0].body
    assert document.clauses[4].body == ["second function"]
    assert document.duplicate_headings == 2


def test_inserted_lettered_subclause_is_a_heading() -> None:
    """An amendment's inserted subclause ("4.3.16a ...") starts its own clause."""
    document = build(make_page(260, [TextLine("4.3.16 HE STA", 70, True, size=10.0), (95, "he text", False),
                                     TextLine("4.3.16a EHT STA", 120, True, size=10.0), (145, "eht text", False)]))
    assert [(clause.clause_id, clause.body) for clause in document.clauses] == [
        ("4.3.16", ["he text"]), ("4.3.16a", ["eht text"])]


def test_underline_running_into_spaces_is_marked() -> None:
    """An underline that starts at the space before a word or ends in the space after the text still marks it."""
    trailing = make_chars("127,", 100.0, 300.0)
    leading = make_chars("that", 200.0, 300.0)
    rules = [rule(100.0, 118.0 + 2.3, 307.8), rule(200.0 - 2.25, 218.0, 307.8)]
    assert mark_revisions(trailing + leading, rules) == 2
    assert "".join(char["text"] for char in trailing) == "[+127,+]"
    assert "".join(char["text"] for char in leading) == "[+that+]"
    wide_gap = make_chars("for", 300.0, 300.0)
    assert mark_revisions(wide_gap, [rule(300.0 - 3.9, 313.5, 307.8)]) == 1  # 3.9 pt of space before the word
    touching = make_chars("STA", 380.0, 400.0) + make_chars("nor", 396.0, 400.0)
    assert mark_revisions(touching, [rule(393.0, 409.5, 407.8)]) == 1  # the "A" box reaches 0.5 pt into the rule
    assert "".join(char["text"] for char in touching) == "STA[+nor+]"
    covered = make_chars("x", 280.0, 330.0) + make_chars("word", 290.0, 330.0)
    assert mark_revisions(covered, [rule(283.0, 308.0, 337.8)]) == 0  # would run over "x", which is not underlined
    too_far = make_chars("word", 300.0, 360.0)
    assert mark_revisions(too_far, [rule(300.0 - 9.5, 318.0, 367.8)]) == 0  # more than one character height


def test_inserted_note_below_a_table_is_copied() -> None:
    """A NOTE an amendment inserts (fully underlined, "[+NOTE ...") is still recognised as the table's note."""
    document = build(
        make_page(270, [(70, "9.30 Fields", True), (100, "Table 9-22—Fields", True),
                        TextLine("[+NOTE 3—Inserted note text.+]", 300, False, size=9.0),
                        TextLine("[+9.31 Inserted subclause+]", 330, True, size=10.0)],
                  tables=[(120, [HEADER_ROW], 290)]),
    )
    assert document.tables[0].notes == ["[+NOTE 3—Inserted note text.+]"]
    assert [(clause.clause_id, clause.title) for clause in document.clauses] == [
        ("9.30", "Fields"), ("9.31", "Inserted subclause")]


def test_continued_heading_inside_a_restarted_subtree() -> None:
    """A "(continued)" heading under a number the standard reused continues that occurrence, not a third one."""
    document = build(
        make_page(280, [(70, "9.1 First", True), (90, "9.1.1 Function", True), (110, "one", False)]),
        make_page(281, [(70, "9.1 Second", True), (90, "9.1.1 Function", True), (110, "two", False)]),
        make_page(282, [(70, "9.1.1 Function (continued)", True), (90, "three", False)]),
    )
    assert [(clause.clause_id, clause.body) for clause in document.clauses] == [
        ("9.1", []), ("9.1.1", ["one"]), ("9.1#2", []), ("9.1.1#2", ["two", "three"])]


def test_box_edge_along_a_label_marks_nothing() -> None:
    """The bottom edge of a drawn box that runs just under a label meets the box's vertical sides: not an underline."""
    label = make_chars("Shaping", 322.8, 158.0, width=3.6, height=7.0)
    bottom = rule(319.6, 351.8, 164.5, thickness=0.48)
    sides = [{"x0": 319.56, "x1": 320.04, "top": 140.5, "bottom": 164.8},
             {"x0": 351.6, "x1": 352.08, "top": 140.8, "bottom": 165.0}]
    assert mark_revisions(label, [bottom, *sides]) == 0
    assert mark_revisions(label, [bottom]) == 1


def glyph(letter: str, x0: float, width: float, bottom: float, size: float) -> dict[str, Any]:
    """Build one pdfplumber-like character with its font size.

    Args:
        letter: Character text.
        x0: Left edge.
        width: Character width.
        bottom: Bottom edge (the top is bottom - size).
        size: Font size.

    Returns:
        A dict with text, x0, x1, top, bottom and size.
    """
    return {"text": letter, "x0": x0, "x1": x0 + width, "top": bottom - size, "bottom": bottom, "size": size}


def test_superscripts_are_kept_apart() -> None:
    """Raised smaller characters become "^(...)": an exponent, footnote letters after a number, a footnote line start.

    Subscripts, small capitals, a far-away small character, an operator before a large sum sign and rotated text
    are left as they are.
    """
    exponent = [glyph("2", 100.0, 4.5, 109.0, 9.0), glyph("1", 104.52, 3.6, 105.0, 7.2),
                glyph("2", 108.12, 3.6, 105.0, 7.2), glyph("–", 113.0, 4.5, 109.0, 9.0)]
    letters = [glyph("1", 80.0, 4.0, 200.0, 7.98), glyph("7", 84.0, 4.0, 200.0, 7.98),
               glyph("a", 88.0, 2.8, 196.4, 6.36), glyph(",", 90.8, 1.6, 196.4, 6.36),
               glyph("b", 94.0, 3.2, 196.4, 6.36)]
    line_start = [glyph("a", 90.0, 3.6, 300.0, 7.25), glyph("T", 96.1, 5.5, 304.0, 9.0),
                  glyph("h", 101.6, 4.5, 304.0, 9.0)]
    subscript = [glyph("N", 100.0, 6.6, 400.0, 9.96), glyph("S", 106.6, 3.9, 402.0, 7.0),
                 glyph("S", 110.5, 3.9, 402.0, 7.0)]
    small_caps = [glyph("x", 100.0, 5.0, 500.0, 10.0), glyph("U", 105.0, 5.0, 500.0, 8.0),
                  glyph("E", 110.0, 5.0, 500.0, 8.0)]
    lone = [glyph("z", 300.0, 3.0, 600.0, 6.0), glyph("y", 320.0, 5.0, 604.0, 10.0)]
    operator = [glyph("=", 100.0, 5.0, 700.0, 10.0), glyph("Σ", 108.0, 12.0, 706.0, 18.0)]
    rotated = [glyph("2", 100.0, 4.5, 809.0, 9.0), {**glyph("1", 104.52, 3.6, 805.0, 7.2), "upright": False}]
    chars = exponent + letters + line_start + subscript + small_caps + lone + operator + rotated
    assert mark_superscripts(chars) == 3
    assert "".join(char["text"] for char in exponent) == "2^(12)–"
    assert "".join(char["text"] for char in letters) == "17^(a,b)"
    assert "".join(char["text"] for char in line_start) == "^(a)Th"
    unchanged = (subscript, small_caps, lone, operator, rotated)
    assert ["".join(char["text"] for char in group) for group in unchanged] == ["NSS", "xUE", "zy", "=Σ", "21"]


def test_lettered_footnotes_below_a_table_are_copied() -> None:
    """Footnote lines starting with a superscript letter (with or without a space after it) right below a table
    become its notes, with their wraps."""
    document = build(
        make_page(230, [(70, "9.25 Classes", True), (100, "Table 9-22—Classes", True),
                        TextLine("^(a) This class lists channels in", 300, False, size=7.25),
                        TextLine("one band.", 310, False, size=9.0),
                        TextLine("^(b)Another footnote.", 320, False, size=7.25),
                        TextLine("Body text after the footnotes.", 340, False, size=10.0),
                        TextLine("^(c) Not right below a table.", 360, False, size=7.25)],
                  tables=[(120, [HEADER_ROW, ["16^(a)", "1/2", "–5"]], 290)]),
    )
    assert document.tables[0].notes == ["^(a) This class lists channels in", "one band.", "^(b)Another footnote."]
    assert "^(c) Not right below a table." in document.clauses[0].body


def test_superscripts_found_in_review() -> None:
    """A superscript far above its base (its line chained through a character in between), one opened by a
    Symbol-font parenthesis off the digits' baseline, a footnote letter after a space or right before its text, and
    a two-digit footnote number are all marked."""
    far = [glyph("2", 100.0, 5.0, 109.96, 9.96), glyph("9", 105.3, 3.5, 103.85, 6.96)]
    bridge = [glyph("(", 200.0, 3.3, 106.4, 8.0)]  # its top lies between the superscript's and the base's
    paren = [glyph("2", 100.0, 5.0, 309.79, 9.96), glyph("(", 105.3, 2.0, 302.48, 6.0),
             glyph("2", 107.76, 3.0, 303.78, 6.0), glyph("3", 110.76, 3.0, 303.78, 6.0),
             glyph(")", 114.0, 2.0, 302.48, 6.0)]
    after_space = [glyph("e", 100.0, 4.4, 409.0, 9.0), glyph("a", 106.8, 3.2, 405.0, 7.25),
                   glyph(".", 110.0, 2.2, 409.0, 9.0)]
    no_space = [glyph("a", 90.0, 3.6, 500.0, 7.25), glyph("R", 93.58, 6.0, 504.0, 9.0)]
    two_digits = [glyph("1", 90.0, 3.2, 600.0, 6.36), glyph("0", 93.2, 3.2, 600.0, 6.36),
                  glyph("T", 98.4, 4.9, 603.6, 7.98)]
    spaced_paren = [glyph("2", 100.0, 4.5, 709.0, 9.0), glyph("(", 106.7, 2.4, 705.0, 7.2),
                    glyph("1", 109.1, 3.6, 705.0, 7.2), glyph(")", 112.7, 2.4, 705.0, 7.2)]
    paren_before_sum = [glyph("(", 300.0, 3.0, 800.0, 10.0), glyph("Σ", 304.0, 12.0, 806.0, 18.0)]
    groups = (far, paren, after_space, no_space, two_digits, spaced_paren, paren_before_sum)
    assert mark_superscripts([char for group in (*groups, bridge) for char in group]) == 6
    marked = ["".join(char["text"] for char in group) for group in groups]
    assert marked == ["2^(9)", "2^((23))", "e^(a).", "^(a)R", "^(10)T", "2^((1))", "(Σ"]


def test_large_operators_and_lone_parentheses_are_not_superscripts() -> None:
    """Text beside a large summation sign is not raised over it, and a Symbol-font parenthesis that is larger than
    the raised text it opens is left alone."""
    beside_sum = [glyph("N", 100.0, 6.0, 900.0, 10.0), glyph("+", 107.0, 5.0, 900.0, 10.0),
                  glyph("\uf0e5", 114.0, 10.0, 904.0, 14.0), glyph("(", 126.0, 3.3, 900.0, 10.0)]
    lone_paren = [glyph("c", 100.0, 4.4, 1009.0, 10.0), glyph("(", 104.6, 2.5, 1004.0, 7.52),
                  glyph("m", 107.3, 4.0, 1005.5, 5.5)]
    assert mark_superscripts(beside_sum + lone_paren) == 0
    assert ["".join(char["text"] for char in group) for group in (beside_sum, lone_paren)] == ["N+\uf0e5(", "c(m"]
