"""Integration checks against the user's own IEEE PDFs (skipped when they are not available).

Set IEEE80211_SPEC_PDF_DIR to the folder holding 80211be-2024.pdf and 80211-2024.pdf. Only numbers and
structure are asserted here; no standard text is stored in the repository.
"""
from __future__ import annotations

import os
from pathlib import Path

import pdfplumber
import pytest

from ieee80211_spec.document import DocumentBuilder, SpecDocument
from ieee80211_spec.pdf_layout import read_page

PDF_DIR = os.environ.get("IEEE80211_SPEC_PDF_DIR", "")


def parse_pages(file_name: str, first: int, last: int) -> SpecDocument:
    """Parse a page range of one of the user's PDFs.

    Args:
        file_name: PDF file name inside IEEE80211_SPEC_PDF_DIR.
        first: First 1-based page.
        last: Last 1-based page (inclusive).

    Returns:
        The document built from those pages.
    """
    path = Path(PDF_DIR) / file_name
    if not PDF_DIR or not path.is_file():
        pytest.skip(f"{file_name} not available (set IEEE80211_SPEC_PDF_DIR)")
    builder = DocumentBuilder()
    with pdfplumber.open(path) as document:
        for number in range(first, last + 1):
            builder.add_page(read_page(document.pages[number - 1]))
    return builder.build()


def test_eht_evm_table_stitched_across_pages() -> None:
    """Table 36-65 (802.11be-2024) spans two pages with a repeated header; EHT-MCS 8 has no row in the source."""
    document = parse_pages("80211be-2024.pdf", 864, 867)
    table = next(table for table in document.tables if table.table_id == "36-65")
    assert table.pdf_pages == [865, 866]
    assert table.printed_pages == ["864", "865"]
    assert len(table.rows) == 17
    assert sum(row[0] == "Modulation" for row in table.rows) == 1
    assert ("256-QAM", "3/4") not in [row[:2] for row in table.rows]
    assert table.rows[9][:3] == ("256-QAM", "5/6", "–32")
    clause = next(clause for clause in document.clauses if clause.clause_id == "36.3.20.4.3")
    assert clause.pdf_pages == [865, 866]
    assert all("Authorized licensed use" not in line for item in document.clauses for line in item.body)


def test_vht_evm_table_continuation_without_header() -> None:
    """Table 21-24 (802.11-2024) continues on the next page with a repeated title but no header row."""
    document = parse_pages("80211-2024.pdf", 3643, 3644)
    table = next(table for table in document.tables if table.table_id == "21-24")
    assert table.pdf_pages == [3643, 3644]
    assert [row[0] for row in table.rows].count("Modulation") == 1
    assert [row[:3] for row in table.rows][-1] == ("256-QAM", "5/6", "–32")
    assert len(table.rows) == 11


def test_last_row_without_bottom_border_and_continuation() -> None:
    """Table 15-4 (802.11-2024) loses its bottom border at the page break; the last row and the continuation stay in."""
    document = parse_pages("80211-2024.pdf", 3300, 3301)
    tables = {table.table_id: table for table in document.tables}
    assert "15-4#2" not in tables
    table = tables["15-4"]
    assert table.pdf_pages == [3300, 3301]
    assert "dot11EDThreshold" in [row[0] for row in table.rows]
    assert [row[0] for row in table.rows].count("Managed object") == 1


def test_merged_cell_text_does_not_split_a_table() -> None:
    """Table 36-31 (802.11be-2024) has merged-cell text outside the detected cells; its parts still join."""
    document = parse_pages("80211be-2024.pdf", 755, 766)
    tables = {table.table_id: table for table in document.tables}
    assert "36-31#2" not in tables
    assert tables["36-31"].pdf_pages == [764, 765, 766]


def test_annex_table_number_and_empty_cells() -> None:
    """Table E-1 (802.11-2024) is found by its annex number; row 3 keeps its empty cell in its column."""
    document = parse_pages("80211-2024.pdf", 5649, 5651)
    table = next(table for table in document.tables if table.table_id == "E-1")
    assert table.width == 8
    assert len(table.rows[3]) == 8
    assert (table.rows[3][0], table.rows[3][4]) == ("3", "")


@pytest.mark.parametrize(("file_name", "first", "last", "figure_page"),
                         [("80211-2024.pdf", 2519, 2521, 2520), ("80211be-2024.pdf", 350, 352, 351)])
def test_figure_labels_are_not_clause_headings(file_name: str, first: int, last: int, figure_page: int) -> None:
    """Small bold labels inside Figure 11-23 ("1. ...") do not start clause 1; the caption gets a drawing marker."""
    document = parse_pages(file_name, first, last)
    assert "1" not in [clause.clause_id for clause in document.clauses]
    marker = f"[Figure 11-23 on PDF page {figure_page}:"
    assert any(line.startswith(marker) for clause in document.clauses for line in clause.body)


def test_footnote_below_a_split_table_and_note_after_it() -> None:
    """Table 10-10 (802.11be-2024) joins across a page footnote; the NOTE printed below it comes with the table."""
    document = parse_pages("80211be-2024.pdf", 331, 333)
    tables = {table.table_id: table for table in document.tables}
    assert "10-10#2" not in tables
    table = tables["10-10"]
    assert table.pdf_pages == [332, 333]
    assert len(table.rows) == 17
    assert table.notes[0].startswith("NOTE 1")


def test_amendment_change_marks_are_kept() -> None:
    """Table E-4 (802.11be-2024): the deleted and the inserted value of a changed cell stay distinguishable."""
    document = parse_pages("80211be-2024.pdf", 961, 961)
    table = next(table for table in document.tables if table.table_id == "E-4")
    assert table.rows[1][0] == "[+137+]"
    assert table.rows[2][0].startswith("[-137-][+138+]")


def test_wrapped_editing_instruction_is_not_a_heading() -> None:
    """802.11be-2024 p170: an instruction line starting with "9.3.1.22.11" does not open that clause before p171."""
    document = parse_pages("80211be-2024.pdf", 170, 171)
    clause = next(clause for clause in document.clauses if clause.clause_id == "9.3.1.22.11")
    assert clause.pdf_pages[0] == 171
    assert document.duplicate_headings == 0


def test_definition_terms_and_wrapped_heading_are_not_clauses() -> None:
    """802.11-2024: bold definition terms (p280-282) and a wrapped heading line (p4491) start no clause."""
    definitions = parse_pages("80211-2024.pdf", 279, 282)
    wrapped = parse_pages("80211-2024.pdf", 4491, 4491)
    for document in (definitions, wrapped):
        assert not {"2.16", "4.32", "6.48", "8.64"} & {clause.clause_id for clause in document.clauses}
    clause = next(clause for clause in wrapped.clauses if clause.clause_id == "28.4.7.3.3")
    assert clause.title.endswith("4.32+4.32 GHz channel")


def test_subclauses_numbered_alike_are_kept_apart() -> None:
    """802.11-2024 numbers two subclauses 8.3.5.17 (p654-655) and two 9.6.7.20 (p1677); each keeps its own text."""
    document = parse_pages("80211-2024.pdf", 654, 655)
    ids = [clause.clause_id for clause in document.clauses]
    assert {"8.3.5.17", "8.3.5.17#2", "8.3.5.17.1#2", "8.3.5.17.4"} <= set(ids)
    assert parse_pages("80211-2024.pdf", 1677, 1677).duplicate_headings == 1


def test_wrapped_captions_and_reprinted_pics_heading() -> None:
    """802.11-2024: caption lines starting with "2.16 GHz" / "6.48 GHz" (p4510, p4616) and the B.4.14 heading
    reprinted on p4928 start no clause."""
    captions = parse_pages("80211-2024.pdf", 4509, 4510)
    secure = parse_pages("80211-2024.pdf", 4615, 4616)
    for document in (captions, secure):
        assert not {"2.16", "6.48"} & {clause.clause_id for clause in document.clauses}
    pics = parse_pages("80211-2024.pdf", 4927, 4928)
    assert "B.4.14#2" not in [clause.clause_id for clause in pics.clauses]
    assert next(clause for clause in pics.clauses if clause.clause_id == "B.4.14").pdf_pages == [4927, 4928]


def test_inserted_lettered_subclause_in_amendment() -> None:
    """802.11be-2024 inserts 4.3.16a (p67); it is its own clause, not text of 4.3.8."""
    document = parse_pages("80211be-2024.pdf", 66, 67)
    clause = next(clause for clause in document.clauses if clause.clause_id == "4.3.16a")
    assert clause.pdf_pages[0] == 67


def test_amendment_underlines_and_inserted_note() -> None:
    """802.11be-2024: underlines ending in a space are marked (Table E-4 channel list, p961); the NOTE inserted
    below Table 9-17 (p117) starts with a change mark and is still copied to the table."""
    cells = [cell for table in parse_pages("80211be-2024.pdf", 961, 961).tables if table.table_id == "E-4"
             for row in table.rows for cell in row]
    assert any(cell.startswith("[+31,") and "[+191+]" in cell for cell in cells)
    table = next(table for table in parse_pages("80211be-2024.pdf", 116, 117).tables if table.table_id == "9-17")
    assert table.notes and table.notes[0].startswith("[+NOTE")


def test_underlined_word_after_a_space_in_base_standard() -> None:
    """802.11-2024 p2067: "that" is underlined together with the space before it."""
    clause = next(clause for clause in parse_pages("80211-2024.pdf", 2067, 2067).clauses
                  if clause.clause_id == "10.25.6.6.3.1")
    assert any("[+that+]" in line for line in clause.body)


def test_figure_lines_along_labels_mark_nothing() -> None:
    """802.11-2024: drawing lines that run under or through figure labels (p2516 timing diagram, p3006 frame
    figure) are not change marks; a real struck-out word (p1818) still is."""
    for first, last in ((2515, 2516), (3005, 3006)):
        document = parse_pages("80211-2024.pdf", first, last)
        assert not any("[-" in line or "[+" in line for clause in document.clauses for line in clause.body
                       if "doze" in line or "Plaintext" in line)
    clause = next(clause for clause in parse_pages("80211-2024.pdf", 1817, 1818).clauses
                  if clause.clause_id == "9.6.24.9")
    assert any("[-is-]" in line for line in clause.body)


def test_underline_starting_in_wide_space() -> None:
    """802.11be-2024 p146: an underline that starts 3.9 pt before "for the following" marks the whole phrase."""
    document = parse_pages("80211be-2024.pdf", 145, 146)
    assert any("[+for the following" in line for clause in document.clauses for line in clause.body)


def test_box_edge_in_figure_is_not_an_underline() -> None:
    """802.11-2024 p3369 (Figure 17-x block diagram): the box edge under "Shaping" is not a change mark."""
    document = parse_pages("80211-2024.pdf", 3368, 3369)
    assert not any("[+" in line and "Shaping" in line for clause in document.clauses for line in clause.body)


def test_underline_starting_inside_the_previous_glyph_box() -> None:
    """802.11be-2024 p112: the underline of "nor an EHT STA" starts 0.5 pt inside the box of the preceding "A"."""
    document = parse_pages("80211be-2024.pdf", 111, 112)
    texts = [line for clause in document.clauses for line in clause.body]
    texts += [cell for table in document.tables for row in table.rows for cell in row]
    assert any("[+nor an EHT STA" in text for text in texts)


def test_superscripts_and_lettered_table_footnotes() -> None:
    """802.11-2024 Table 16-4 keeps the exponent of 2^12 apart; Table E-1 keeps its footnote letters apart and returns
    the lettered footnotes printed below it."""
    table = next(table for table in parse_pages("80211-2024.pdf", 3325, 3325).tables if table.table_id == "16-4")
    assert ("aPSDUMaxLength", "2^(12) – 1 octets") in table.rows
    annex = parse_pages("80211-2024.pdf", 5649, 5652)
    operating = next(table for table in annex.tables if table.table_id == "E-1")
    marked = [row[0] for row in operating.rows if row[0].startswith(("16", "17", "18"))]
    assert marked == ["16^(a)", "17^(a, b)", "18^(a, b)"]
    assert [note[:5] for note in operating.notes if note.startswith("^(")] == ["^(a) ", "^(b) "]


def page_texts(file_name: str, number: int) -> list[str]:
    """Read one page of the user's PDFs and return its body lines and table cells.

    Args:
        file_name: PDF file name inside IEEE80211_SPEC_PDF_DIR.
        number: 1-based page.

    Returns:
        Line texts followed by cell texts.
    """
    path = Path(PDF_DIR) / file_name
    if not PDF_DIR or not path.is_file():
        pytest.skip(f"{file_name} not available (set IEEE80211_SPEC_PDF_DIR)")
    with pdfplumber.open(path) as document:
        layout = read_page(document.pages[number - 1])
    cells = [cell for table in layout.tables for row in table.rows for cell in row]
    return [line.text for line in layout.lines] + cells


def test_superscripts_found_in_review() -> None:
    """Exponents raised far above their base or opened by a Symbol-font parenthesis, a footnote letter after a space
    or set without one, and two-digit footnote numbers are marked (802.11-2024 p1989, p3355, p1418, p1433, p262,
    p3369; 802.11be-2024 p597)."""
    assert any("mod 2 ^(9)" in text for text in page_texts("80211-2024.pdf", 1989))
    assert any("x ^(7) + x ^(4) + 1" in text for text in page_texts("80211-2024.pdf", 3355))
    assert any("2 ^((13+" in text for text in page_texts("80211-2024.pdf", 1418))
    assert any("2 ^((23+" in text for text in page_texts("80211be-2024.pdf", 597))
    assert any(text.endswith(" ^(a).") for text in page_texts("80211-2024.pdf", 1433))
    footnotes = [text[:5] for text in page_texts("80211-2024.pdf", 262) if text.startswith("^(")]
    assert footnotes == ["^(13)", "^(14)", "^(15)", "^(16)", "^(17)", "^(18)"]
    table = next(table for table in parse_pages("80211-2024.pdf", 3369, 3369).tables if table.table_id == "17-19")
    assert [note[:4] for note in table.notes] == ["^(a)"]


def test_text_beside_large_operators_is_not_superscript() -> None:
    """Body text next to a large summation sign keeps its plain form (802.11-2024 p947 in 9.4.2.7; 802.11be-2024
    p823 in 36.3.13.5)."""
    assert not any("^(" in text for text in page_texts("80211-2024.pdf", 947))
    runs = [part.split(")", 1)[0] for text in page_texts("80211be-2024.pdf", 823) for part in text.split("^(")[1:]]
    assert runs and max(len(run) for run in runs) <= 12
