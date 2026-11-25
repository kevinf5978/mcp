"""Tests for clause and table assembly (document.py) with synthetic layouts."""
from __future__ import annotations

import pytest

from ieee80211_spec.document import DocumentBuilder, SpecDocument, detect_doc_id
from ieee80211_spec.pdf_layout import PageLayout, closing_lines, find_printed_page, join_cell_lines, table_frame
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


def test_duplicate_heading_appends_to_first_occurrence() -> None:
    """A repeated clause number continues the first clause and is counted."""
    document = build(
        make_page(60, [(70, "9.6 Part", True), (90, "first", False), (110, "9.6 Part", True), (130, "second", False)])
    )
    assert len(document.clauses) == 1
    assert document.clauses[0].body == ["first", "second"]
    assert document.duplicate_headings == 1


def test_doc_id_detection_and_error() -> None:
    """The designation comes from the running headers; without one, build() asks for it."""
    assert detect_doc_id(["IEEE Std 802.11be-2024", "IEEE Std 802.11be-2024", "Part 11"]) == "IEEE Std 802.11be-2024"
    builder = DocumentBuilder()
    builder.add_page(make_page(1, [(70, "9.1 Part", True)], header="no designation"))
    with pytest.raises(ValueError, match="document id"):
        builder.build()
    assert builder.build("IEEE Std 802.11-2024").doc_id == "IEEE Std 802.11-2024"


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
