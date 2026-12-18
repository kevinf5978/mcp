"""Plain-text rendering shared by the CLI and the MCP server, so both return the same text."""
from __future__ import annotations

from typing import TYPE_CHECKING

from ieee80211_spec.store import ClauseRecord, SearchPage, SpecInfo, TableRecord, TocPage

if TYPE_CHECKING:
    from ieee80211_spec.candidates import Candidates

CANDIDATES_HEADER = ("Loose candidates (not evidence): a candidate need not match every word of the search and may "
                     "ignore conditions of the question; a general rule found on a short topic may hold exceptions "
                     "that the hits above describe, or the reverse. Read each with get_clause or get_table before "
                     "using it and answer only from what you read there; if none fits, say the standard text was not "
                     "found.")


def page_span(pdf_pages: list[int], printed_pages: list[str | None]) -> str:
    """Describe the PDF and printed page range of a clause or table.

    Args:
        pdf_pages: 1-based PDF page numbers.
        printed_pages: Printed page numbers (None when unknown).

    Returns:
        Text such as "PDF p4326-4327 (printed 4325-4326)".
    """
    if not pdf_pages:
        return "page unknown"
    pdf = f"p{pdf_pages[0]}" if len(pdf_pages) == 1 else f"p{pdf_pages[0]}-{pdf_pages[-1]}"
    known = [page for page in printed_pages if page]
    if not known:
        return f"PDF {pdf}"
    printed = known[0] if known[0] == known[-1] else f"{known[0]}-{known[-1]}"
    return f"PDF {pdf} (printed {printed})"


def render_specs(specs: list[SpecInfo]) -> str:
    """List the imported standards.

    Args:
        specs: Standards from SpecIndex.list_specs().

    Returns:
        One line per standard, or a hint when nothing is imported.
    """
    if not specs:
        return "No standard imported yet. Import a PDF first: ieee80211-spec import <file.pdf>"
    lines = []
    for spec in specs:
        untitled = (f", {spec.untitled_table_regions} untitled table regions kept as text"
                    if spec.untitled_table_regions else "")
        lines.append(
            f"{spec.doc_id}: {spec.page_count} pages, {spec.clause_count} clauses, {spec.table_count} tables"
            f"{untitled} (file {spec.file_name}, sha256 {spec.file_sha256[:12]}..., imported {spec.imported_at})"
        )
    return "\n".join(lines)


def render_toc(records: list[ClauseRecord], base_level: int | None = None) -> str:
    """Render a clause list indented by level.

    Args:
        records: Clauses from SpecIndex.toc() (or one page of them).
        base_level: Level printed without indent (default: the smallest level in records).

    Returns:
        One line per clause, or a hint when the filter matched nothing.
    """
    if not records:
        return "No clause matches. Check the clause prefix, or list the top levels with a smaller depth."
    base = min(record.level for record in records) if base_level is None else base_level
    return "\n".join(
        f"{'  ' * (record.level - base)}{record.clause_id} {record.title} "
        f"[{page_span(record.pdf_pages[:1], record.printed_pages[:1])}]"
        for record in records
    )


def render_toc_page(page: TocPage) -> str:
    """Render one page of a clause list; the pages joined without their hints equal render_toc() of the whole list.

    Args:
        page: Result of SpecIndex.toc_page().

    Returns:
        One line per clause, plus a continuation hint when more pages follow.
    """
    if not page.records and page.total:
        return f"No more clauses: the list has {page.total}. Repeat the request without a cursor to start again."
    text = render_toc(page.records, page.base_level)
    if page.next_cursor:
        last = page.first_number + len(page.records) - 1
        text += (f"\n\n[Clauses {page.first_number}-{last} of {page.total}. "
                 f"Request the next part with cursor {page.next_cursor}]")
    return text


def render_clause(record: ClauseRecord, body_page: str, next_cursor: str | None) -> str:
    """Render one clause page with its source line.

    Args:
        record: Clause from SpecIndex.get_clause().
        body_page: The part of the body to show (see store.page_text()).
        next_cursor: Cursor for the next part, or None when complete.

    Returns:
        Source line, title and text, plus a continuation hint when truncated.
    """
    pages = page_span(record.pdf_pages, record.printed_pages)
    text = f"{record.doc_id}, clause {record.clause_id} {record.title} [{pages}]"
    if record.other_occurrences:
        text += (f"\nThe standard numbers another clause alike: {', '.join(record.other_occurrences)} "
                 "(a different subclause; read it too).")
    if next_cursor:
        text += "\n[Incomplete: the clause continues after this part. Request the rest with the cursor at the end.]"
    text += f"\n\n{body_page.rstrip()}"
    if next_cursor:
        text += f"\n\n[Truncated. Request the next part with cursor {next_cursor}]"
    return text


def render_table(record: TableRecord) -> str:
    """Render a table as Markdown with its source line.

    Args:
        record: Table from SpecIndex.get_table().

    Returns:
        Source line, a Markdown table (cells kept as extracted; "|" escaped), the NOTE lines and lettered footnotes
        printed right below the table, and the other tables with the same number.
    """
    header = (f"{record.doc_id}, Table {record.table_id} {record.title} (clause {record.clause_id}) "
              f"[{page_span(record.pdf_pages, record.printed_pages)}]")
    if not record.rows:
        text = f"{header}\n\n(no rows extracted)"
    else:
        width = max(len(row) for row in record.rows)
        lines = []
        for index, row in enumerate(record.rows):
            cells = [cell.replace("|", "\\|") for cell in row] + [""] * (width - len(row))
            lines.append("| " + " | ".join(cells) + " |")
            if index == 0:
                lines.append("|" + " --- |" * width)
        text = f"{header}\n\n" + "\n".join(lines)
    if record.notes:
        text += "\n\nPrinted right below the table:\n" + "\n".join(record.notes)
    if record.other_occurrences:
        others = ", ".join(f"Table {table_id}" for table_id in record.other_occurrences)
        text += (f"\n\nThe same table number also appears as {others}: a part not joined to this one, or a copy "
                 "in an amendment's instructions. Read it too.")
    return text


def render_hits(page: SearchPage) -> str:
    """Render one page of search hits, numbered by rank.

    Args:
        page: Result of SpecIndex.search().

    Returns:
        Numbered hits with snippets and a continuation hint, or a hint when nothing matched; after known terms were
        expanded, first a short list of what was searched.
    """
    expanded = ""
    if page.notes:
        expanded = "\n".join(["Searched known terms also in the standard's wording (search_terms.json):",
                              *(f"- {note}" for note in page.notes)]) + "\n\n"
    if not page.hits:
        return expanded + ("No match: no clause or table contains every word. This does not show the standard lacks "
                           "the topic; try fewer or other English keywords (2-5), for example: spectral mask 2.4 GHz.")
    blocks = [expanded.removesuffix("\n")] if expanded else []
    for number, hit in enumerate(page.hits, start=page.first_number):
        label = "clause" if hit.kind == "clause" else "Table"
        blocks.append(f"{number}. {hit.doc_id}, {label} {hit.ref} {hit.title}\n   {hit.snippet.replace(chr(10), ' ')}")
    if page.next_cursor:
        blocks.append(f"\n[More results. Request the next page with cursor {page.next_cursor}]")
    return "\n".join(blocks)


def render_candidates(found: Candidates) -> str:
    """Render loose candidates as a section of their own, numbered C1, C2, ... (no cursor).

    Args:
        found: Result of candidates.find_candidates().

    Returns:
        The header saying they are not evidence, the notes, then each candidate with what it was found by.
    """
    lines = [CANDIDATES_HEADER, *(f"- {note}" for note in found.notes)]
    if not found.items:
        lines.append("No candidates found.")
    for number, item in enumerate(found.items, start=1):
        hit = item.hit
        label = "clause" if hit.kind == "clause" else "Table"
        lines.append(f"C{number}. {hit.doc_id}, {label} {hit.ref} {hit.title} [{item.basis}]".replace("  [", " ["))
        if hit.snippet:
            lines.append(f"    {hit.snippet.replace(chr(10), ' ')}")
    return "\n".join(lines)


def render_search(page: SearchPage, found: Candidates | None) -> str:
    """Render a search answer: the hits (render_hits(), unchanged), then any loose candidates.

    Args:
        page: Result of SpecIndex.search().
        found: Loose candidates, or None.

    Returns:
        The answer text.
    """
    text = render_hits(page)
    return f"{text}\n\n{render_candidates(found)}" if found else text
