"""MCP server (stdio) for read-only retrieval from the local IEEE 802.11 index.

The tools return the same text as the CLI (both use render.py). The data folder comes from --data-dir or the
IEEE80211_SPEC_DATA environment variable; every call opens the index anew, so a re-import is used by the next call
and the server starts even before anything is imported. Tool errors say what is wrong and how to fix it without
quoting the caller's arguments, and the server logs at WARNING, so tool arguments and standard text stay out of the
log.
"""
from __future__ import annotations

import argparse
import io
import logging
import sys
from collections.abc import Callable
from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, InputRequiredResult, ToolAnnotations
from pydantic import Field, ValidationError

from ieee80211_spec.paths import DATA_DIR_ENV, resolve_data_dir, resolve_index_path
from ieee80211_spec.render import render_clause, render_hits, render_specs, render_table, render_toc_page
from ieee80211_spec.store import (MAX_SEARCH_LIMIT, MIN_PAGE_CHARS, TOC_PAGE_CHARS, TOC_PAGE_ENTRIES, SpecError,
                                  SpecIndex, page_text)
from ieee80211_spec.sync import sync_index

LOGGER = logging.getLogger(__name__)
SERVER_NAME = "ieee80211-spec"
MAX_CLAUSE_CHARS = 20000
MAX_TOC_ENTRIES = 1000
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)

AGENT_RULES = """\
Local IEEE 802.11 standard text (only the standards the user imported). Answer from what these tools return.

- Versions: unless the user names another imported version, use IEEE Std 802.11-2024 for HT / VHT / HE and
  IEEE Std 802.11be-2024 for EHT. Cite a base standard and an amendment separately; do not merge them.
- Search with 2-5 English keywords in the standard's own terms; every word must occur. Examples: EVM ->
  "transmitter constellation error" or "relative constellation error"; preamble puncturing -> "punctured";
  type units as printed ("µs", not "us"). Translate Chinese questions to such keywords first.
- No match does not show that the standard lacks the topic: try fewer or other words, or browse get_toc.
- For configuration or limit questions, first check that the configuration exists (for example the MCS, bandwidth
  and NSS combination); if a needed condition is missing from the question, say which one instead of guessing.
- Keep apart, and label: quoted standard text with its source (standard, clause or table, PDF page), your
  calculations (for example dBr to dBm/MHz), and your interpretation.
- Apply limits and boundaries exactly as written (<, <=, "greater than"). Do not argue that measurement resolution,
  uncertainty or a tiny difference makes the verdict the same; if a test policy is needed, say it is not in the
  standard.
- If the standard gives no value, say so. Do not fill it in from a neighbouring MCS, another PHY or another
  measurement, and do not propose a substitute limit. Without the PDF page you cannot tell whether the value is
  missing from the standard or from the extracted text: say both are possible, not which is more likely.
- Do not narrow or widen a requirement beyond its wording: "even if X is lower than Y" does not mean "only if".
- An answer marked incomplete or ending with a cursor is not the whole clause: request the next part before
  answering.
- Figures, equations and superscripts split across lines need the PDF page given in the answer. If you cannot view
  it, say the point is unchecked rather than guessing.
- Marks: in an amendment, [+text+] / [-text-] are insertions / deletions; read them with the editing instruction
  above them. In a base standard they only show text printed underlined or struck through. ^(...) is a superscript:
  an exponent, a footnote reference or a footnote letter; check the table's footnotes before reading it as a power.
- When an answer says the standard numbers another clause or table alike, read that one too.
- A table's clause is where it is printed; tables float, so search "Table x-y" to find the clause that introduces it
  before citing that clause.
- Pages before clause 1 (title page, abstract, introduction) are not indexed.
"""


class SpecServer(MCPServer[Any]):
    """MCPServer whose argument-validation errors name the fields and rules but not the values sent."""

    async def call_tool(self, name: str, arguments: dict[str, Any],
                        context: Context[Any, Any] | None = None) -> CallToolResult | InputRequiredResult:
        """Call a tool; an argument-validation error is re-raised without the rejected values.

        Args:
            name: Tool name.
            arguments: Tool arguments as sent by the client.
            context: Request context.

        Returns:
            The tool result.

        Raises:
            ToolError: For an unknown tool, invalid arguments (values withheld) or a failing tool.
        """
        try:
            return await super().call_tool(name, arguments, context)
        except ToolError as error:
            cause = error.__cause__
            if not isinstance(cause, ValidationError):
                raise
            problems = "; ".join(f"{'.'.join(str(part) for part in item['loc']) or 'arguments'}: {item['msg']}"
                                 for item in cause.errors(include_url=False, include_input=False))
            raise ToolError(f"Invalid arguments for {name}: {problems}.") from cause


def _call(tool: str, query: Callable[[], str]) -> str:
    """Run one tool query and turn failures into tool errors that quote nothing the caller typed.

    Args:
        tool: Tool name (for the log).
        query: Function producing the tool's text.

    Returns:
        The tool's text.

    Raises:
        ToolError: With the redacted SpecError message, or a generic message for an unexpected failure.
    """
    try:
        return query()
    except SpecError as error:
        raise ToolError(error.redacted) from None
    except Exception as error:  # pylint: disable=broad-exception-caught
        # Exception messages and tracebacks can carry arguments or standard text: log the type only.
        LOGGER.error("Tool %s failed unexpectedly (%s).", tool, type(error).__name__)
        raise ToolError(f"Internal error in {tool} ({type(error).__name__}). Try again; if it persists, "
                        "re-import the PDFs.") from None


def create_server(data_dir: str | None = None) -> SpecServer:
    """Create the MCP server with its five retrieval tools.

    Args:
        data_dir: Data folder holding the index, or None to use the IEEE80211_SPEC_DATA environment variable
            (read on every call).

    Returns:
        The server (not yet running).
    """
    server = SpecServer(SERVER_NAME, instructions=AGENT_RULES, log_level="WARNING")

    def index() -> SpecIndex:
        return SpecIndex(resolve_index_path(data_dir))

    @server.tool(annotations=READ_ONLY, structured_output=False)
    def list_specs() -> str:
        """List the imported standards (designation, pages, clauses, tables, source file and hash).

        Call this first to see which standards and versions are available.
        """
        return _call("list_specs", lambda: render_specs(index().list_specs()))

    @server.tool(annotations=READ_ONLY, structured_output=False)
    def get_toc(spec: Annotated[str, Field(description='Standard, e.g. "802.11-2024" or "11be"')],
                clause: Annotated[str | None, Field(description="Only this clause and its subclauses, "
                                                                "e.g. 27.3.21")] = None,
                depth: Annotated[int | None, Field(ge=1, description="Maximum number of clause number parts")] = None,
                cursor: Annotated[str | None, Field(description="Cursor from the end of the previous page")] = None,
                max_entries: Annotated[int, Field(ge=1, le=MAX_TOC_ENTRIES)] = TOC_PAGE_ENTRIES) -> str:
        """List the clauses of a standard with their PDF pages, one page at a time.

        Narrow the list with clause and depth (the whole 802.11-2024 list has over 6000 clauses). A cursor at the
        end means more clauses follow.
        """
        return _call("get_toc", lambda: render_toc_page(index().toc_page(
            spec, clause, depth, cursor=cursor, max_entries=max_entries, max_chars=TOC_PAGE_CHARS)))

    @server.tool(annotations=READ_ONLY, structured_output=False)
    def get_clause(spec: Annotated[str, Field(description='Standard, e.g. "802.11-2024" or "11be"')],
                   clause: Annotated[str, Field(description='Clause number, e.g. "27.3.21.4.3", or an annex '
                                                            'letter such as "B"')],
                   cursor: Annotated[str | None, Field(description="Cursor from the end of the previous part")] = None,
                   max_chars: Annotated[int, Field(ge=MIN_PAGE_CHARS, le=MAX_CLAUSE_CHARS)] = 6000) -> str:
        """Read one clause with its standard, number, title and PDF / printed pages.

        Long clauses come in parts of at most max_chars (200-20,000); a part marked incomplete ends with a cursor
        for the rest.
        """
        def query() -> str:
            record = index().get_clause(spec, clause)
            body_page, next_cursor = page_text(record, cursor, max_chars)
            return render_clause(record, body_page, next_cursor)
        return _call("get_clause", query)

    @server.tool(annotations=READ_ONLY, structured_output=False)
    def get_table(spec: Annotated[str, Field(description='Standard, e.g. "802.11-2024" or "11be"')],
                  table: Annotated[str, Field(description='Table number, e.g. "27-56"')]) -> str:
        """Read one whole table as Markdown, with its source, the notes printed below it and same-numbered parts."""
        return _call("get_table", lambda: render_table(index().get_table(spec, table)))

    @server.tool(annotations=READ_ONLY, structured_output=False)
    def search_spec(query: Annotated[str, Field(description="2-5 English keywords in the standard's terms; "
                                                            "every word must occur")],
                    spec: Annotated[str | None, Field(description="Restrict to one standard")] = None,
                    limit: Annotated[int, Field(ge=1, le=MAX_SEARCH_LIMIT)] = 10,
                    cursor: Annotated[str | None, Field(description="Cursor from the previous page of the same "
                                                                    "search")] = None) -> str:
        """Full-text search over clauses and tables, best match first, with a text excerpt per hit."""
        return _call("search_spec", lambda: render_hits(index().search(query, spec, limit, cursor)))

    return server


def main(argv: list[str] | None = None) -> int:
    """Start the server on stdio.

    Args:
        argv: Arguments without the program name (default: sys.argv[1:]).

    Returns:
        Process exit code.
    """
    parser = argparse.ArgumentParser(prog="ieee80211-spec-mcp", description=__doc__)
    parser.add_argument("--data-dir", help=f"data folder holding the index (default: ${DATA_DIR_ENV})")
    parser.add_argument("--check", action="store_true",
                        help="print the imported standards (as list_specs does) and exit instead of serving")
    parser.add_argument("--sync-index", metavar="FOLDER",
                        help="copy FOLDER/ieee80211_spec.sqlite into the data folder when it changed, then exit")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    if (args.sync_index is not None or args.check) and isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    if args.sync_index is not None:
        try:
            message = sync_index(args.sync_index, resolve_data_dir(args.data_dir))
        except SpecError as error:
            # Exit code 2: Claude Code shows a SessionStart hook's stderr to the user (and starts the session anyway).
            print(f"ieee80211-spec: {error}", file=sys.stderr)
            return 2
        if message:
            print(message)
        return 0
    if args.check:
        try:
            print(render_specs(SpecIndex(resolve_index_path(args.data_dir)).list_specs()))
        except SpecError as error:
            print(f"Error: {error}", file=sys.stderr)
            return 2
        return 0
    create_server(args.data_dir).run("stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
