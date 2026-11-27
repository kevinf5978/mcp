"""Shared helpers for tests: synthetic page layouts (no IEEE text is used in unit tests)."""
from __future__ import annotations

from typing import Any

from ieee80211_spec.pdf_layout import PageLayout, TableBlock, TextLine


def make_page(
    pdf_page: int,
    lines: list[tuple[Any, ...] | TextLine],
    tables: list[tuple[Any, ...]] | None = None,
    printed_page: str | None = None,
    header: str = "IEEE Std 802.11zz-2030",
) -> PageLayout:
    """Build a synthetic PageLayout.

    Args:
        pdf_page: 1-based PDF page number.
        lines: (top, text, bold) or (top, text, bold, x0, x1) for each body line, or a TextLine (to set the font
            size or the footnote flag).
        tables: (top, rows), (top, rows, bottom) or (top, rows, bottom, x0, x1) for each table region.
        printed_page: Printed page number (default: pdf_page - 1 as text).
        header: Running header line carrying the designation.

    Returns:
        The page layout.
    """
    return PageLayout(
        pdf_page=pdf_page,
        printed_page=printed_page if printed_page is not None else str(pdf_page - 1),
        header_lines=(header,),
        lines=tuple(
            entry if isinstance(entry, TextLine) else
            TextLine(text=entry[1], top=entry[0], bold=entry[2],
                     x0=entry[3] if len(entry) > 3 else None, x1=entry[4] if len(entry) > 4 else None)
            for entry in lines
        ),
        tables=tuple(
            TableBlock(top=entry[0], rows=tuple(tuple(row) for row in entry[1]),
                       bottom=entry[2] if len(entry) > 2 else None,
                       x0=entry[3] if len(entry) > 3 else None, x1=entry[4] if len(entry) > 4 else None)
            for entry in (tables or [])
        ),
    )
