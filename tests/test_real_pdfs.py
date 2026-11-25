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
