"""MCP server (stdio) for read-only retrieval from the local IEEE 802.11 index.

The tools return the same text as the CLI (both use render.py). The data folder comes from --data-dir or the
IEEE80211_SPEC_DATA environment variable; every call opens the index anew, so a re-import is used by the next call
and the server starts even before anything is imported. With --index-from the server copies a shared index in a
background thread while it serves (see sync.py); tools then explain a missing index by that copy, and add a note to
their answers when this session's copy did not confirm the index is current. With --bundled-index the data folder is
the plugin folder holding this program's folder, where make_bundle.ps1 -WithIndex puts the index (the same setting
works in every AI tool, whatever variables it fills in). Tool errors say what is wrong and how to
fix it without quoting the caller's arguments, and the server logs at WARNING, so tool arguments and standard text
stay out of the log.
"""
from __future__ import annotations

import argparse
import io
import logging
import os
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, InputRequiredResult, ToolAnnotations
from pydantic import Field, ValidationError

from ieee80211_spec.candidates import search_text
from ieee80211_spec.paths import (DATA_DIR_ENV, SYNC_DIR_NAME, resolve_data_dir, resolve_index_path,
                                  resolve_sync_dir)
from ieee80211_spec.render import render_clause, render_specs, render_table, render_toc_page
from ieee80211_spec.session_context import hook_output
from ieee80211_spec.store import (MAX_SEARCH_LIMIT, MIN_PAGE_CHARS, TOC_PAGE_CHARS, TOC_PAGE_ENTRIES, SpecError,
                                  SpecIndex, page_text)
from ieee80211_spec.sync import SyncResult, SyncState, index_problem, sync_index
from ieee80211_spec.vectors import VECTOR_DIR_ENV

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
  type units as printed ("µs", not "us"). Translate Chinese questions to such keywords first. search_spec also
  searches a few known terms (EVM, SEM, CFO, RX sensitivity and their Chinese names) in the standard's wording and
  lists them at the top of its answer; other words, Chinese included, must occur as typed.
- No match does not show that the standard lacks the topic: try fewer or other words, or browse get_toc.
  A "Loose candidates" section (after No match, or after the hits of a long query) gives leads, not evidence, and
  may ignore conditions: read the clause or table with get_clause / get_table and answer only from that text.
- Search short with the core English words, and answer once what you read is enough; do not add tool calls.
- Read before answering: a search hit or candidate line is not the standard's text. Answer only after reading at
  least one clause or table that addresses the question with get_clause / get_table. If none was read, or none
  fits, search once more with a short topic (2-3 words: the object and its property or action, for example
  "<object> setting") and read the best fit; if still nothing fits, say the answer is unverified, not that the
  standard has no rule.
- General rule and exceptions: hits on a procedure, mode or special case do not replace the general rule. When
  the question asks what is allowed or required in general, also read the general clause (often titled with the
  short topic, in the PHY or general clause) and the exceptions it or the hits state; give the general rule first,
  then each exception with its condition. Do not turn an exception into the rule or the rule into "no
  requirement".
- For configuration or limit questions, first check that the configuration exists (for example the MCS, bandwidth
  and NSS combination); if a needed condition is missing from the question, say which one instead of guessing.
- Counts and parameters: take them from the parameter or allocation table of the exact mode asked (OFDMA or
  non-OFDMA, RU / MRU, PHY, bandwidth); read its header and column definitions, and do not infer from another mode's
  table when that mode has its own. For subcarriers search "subcarrier allocation" or "number of pilot subcarriers":
  a total (for example N_SD,total) is not the per-rate-table value (N_SD).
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
- Transmit spectral masks: the figures are examples not drawn to scale; take the levels and breakpoints from the
  clause text, never from figure labels, and give them as a table. When you can draw charts, plot the mask from
  that table in the shape the clause states for that PHY (slopes or steps, outer level) and label the plot as
  redrawn from the text, not the IEEE figure. Where the text leaves part of the shape to a figure
  (for example EHT preamble puncturing), draw only what the text defines and say the rest is unchecked.
- Marks: in an amendment, [+text+] / [-text-] are insertions / deletions; read them with the editing instruction
  above them. In a base standard they only show text printed underlined or struck through. ^(...) is a superscript:
  an exponent, a footnote reference or a footnote letter; check the table's footnotes before reading it as a power.
- When an answer says the standard numbers another clause or table alike, read that one too.
- A table's clause is where it is printed; tables float, so search "Table x-y" to find the clause that introduces it
  before citing that clause.
- Pages before clause 1 (title page, abstract, introduction) are not indexed.
"""
NOT_YET = ("Do not answer questions about the standard from memory; tell the user that the IEEE 802.11 index is not "
           "available yet and to ask again a little later.")


class BackgroundSync:
    """Copy the shared index in a background thread and tell the tools how this session's copy went.

    Tools still open the index anew on every call, so an index that this or another process copies in is used at
    once; this class only explains a missing index and adds a note when the copy did not confirm the index.
    """

    def __init__(self, source_folder: str, data_dir: Path) -> None:
        """Prepare the copy (not started).

        Args:
            source_folder: Shared index folder built into the package.
            data_dir: Local data folder (see resolve_sync_dir()).
        """
        self._source_folder = source_folder
        self._data_dir = data_dir
        self._done = threading.Event()
        self._result: SyncResult | None = None
        self._error = ""

    def start(self) -> None:
        """Start the copy in a daemon thread, so that the server ends with stdin without waiting for it (an
        interrupted copy leaves the local index as it was; the next start copies again)."""
        threading.Thread(target=self.run, name="index-sync", daemon=True).start()

    def run(self) -> None:
        """Copy the shared index (sync_index() with the source built in) and record the outcome."""
        try:
            self._result = sync_index(self._source_folder, self._data_dir, fixed_source=True)
            if self._result.state is not SyncState.CURRENT:
                LOGGER.warning("Index sync: %s", self._result.message)
        except SpecError as error:
            self._error = str(error)
            LOGGER.warning("Index sync failed: %s", error)
        except Exception as error:  # pylint: disable=broad-exception-caught
            # The thread must still record an outcome, or the tools would report a copy in progress for ever.
            self._error = f"Copying the shared IEEE 802.11 index failed unexpectedly ({type(error).__name__})."
            LOGGER.error("Index sync failed unexpectedly (%s).", type(error).__name__)
        finally:
            self._done.set()

    def explain_missing(self, error: SpecError) -> SpecError:
        """Explain why the local index cannot be opened, by this session's copy.

        Args:
            error: The error from opening the local index.

        Returns:
            The error to report: the copy is running or another process was copying when this session started (ask
            again later; restart if that copy does not finish), the copy failed (its message), or the original error
            when the copy finished without a problem.
        """
        if not self._done.is_set():
            return SpecError(f"The IEEE 802.11 index is being copied from the shared folder. {NOT_YET}")
        if self._error:
            return SpecError(f"{self._error} {NOT_YET}")
        if self._result is not None and self._result.state is SyncState.BUSY:
            return SpecError("Another session was copying the IEEE 802.11 index from the shared folder when this "
                             f"session started. {NOT_YET} If this answer repeats, the user should restart the AI tool.")
        return error

    def note(self) -> str:
        """Return the line added to every answer when this session's copy did not confirm the index ("" otherwise)."""
        if not self._done.is_set():
            return ""
        if self._error:
            message = self._error
        elif self._result is not None and self._result.state in (SyncState.UNCONFIRMED, SyncState.STAMP_FAILED):
            message = self._result.message
        else:
            return ""
        return f"\n\nIndex update note for the user (from the start of this session): {message}"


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


def _call_tool(tool: str, query: Callable[[], str]) -> str:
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


def create_server(data_dir: str | None = None, index_sync: BackgroundSync | None = None) -> SpecServer:
    """Create the MCP server with its five retrieval tools.

    Args:
        data_dir: Data folder holding the index, or None to use the IEEE80211_SPEC_DATA environment variable
            (read on every call).
        index_sync: The background copy of a shared index into data_dir (--index-from), or None.

    Returns:
        The server (not yet running).
    """
    server = SpecServer(SERVER_NAME, instructions=AGENT_RULES, log_level="WARNING")

    def index() -> SpecIndex:
        """Open the index for one call; with a background copy, the index must also pass the copy's checks (without
        the integrity check), and a missing or unusable index is explained by that copy."""
        try:
            path = resolve_index_path(data_dir)
            opened = SpecIndex(path)
            if index_sync is not None:
                problem = index_problem(path, integrity=False)
                if problem:
                    raise SpecError(f"The local IEEE 802.11 index {path} cannot be used ({problem}).")
            return opened
        except SpecError as error:
            if index_sync is None:
                raise
            raise index_sync.explain_missing(error) from error

    def _call(tool: str, query: Callable[[], str]) -> str:
        """Run one tool query (see _call_tool()) and add the background copy's note to the answer."""
        text = _call_tool(tool, query)
        return text + index_sync.note() if index_sync is not None else text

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
    def search_spec(query: Annotated[str, Field(description="2-5 keywords; every word must occur, except that a "
                                                            "known term (EVM, SEM, CFO, RX sensitivity, Chinese "
                                                            "names such as 頻譜遮罩 or 最低靈敏度) needs one of its "
                                                            "wordings. Give the standard in spec, not here")],
                    spec: Annotated[str | None, Field(description="Restrict to one standard")] = None,
                    limit: Annotated[int, Field(ge=1, le=MAX_SEARCH_LIMIT)] = 10,
                    cursor: Annotated[str | None, Field(description="Cursor from the previous page of the same "
                                                                    "search")] = None,
                    expand: Annotated[bool, Field(description="Also search known terms (EVM, SEM, CFO, RX "
                                                              "sensitivity and some Chinese names) in the "
                                                              "standard's wording, and give loose candidates after No "
                                                              "match or a long query's hits; false searches only the "
                                                              "words as "
                                                              "typed")] = True) -> str:
        """Full-text search over clauses and tables, best match first, with a text excerpt per hit.

        Known terms are expanded and listed at the top of the answer; other words, Chinese included, must occur as
        typed. On the first page, after No match or after the hits of a long query, a separate "Loose candidates"
        section may follow (short-topic leads such as a general rule): leads that may ignore conditions, not
        evidence; read them with get_clause / get_table before answering. For counts, find
        the asked mode's own parameter or allocation table (e.g. "subcarrier allocation", "number of pilot
        subcarriers") and check its column definitions.
        """
        return _call("search_spec", lambda: search_text(index(), query, spec, limit, cursor, expand))

    return server


def _sync_for_hook(source_folder: str, data_dir: str | None) -> int:
    """Run --sync-index for the Claude Code plugin's session-start hook.

    Args:
        source_folder: Shared index folder from the plugin setting.
        data_dir: Value of --data-dir, or None.

    Returns:
        0 after printing the result line for the model (if any); 2 after printing a failure, or an update whose
        record could not be written, to stderr (Claude Code shows a SessionStart hook's stderr to the user with exit
        code 2, and starts the session anyway).
    """
    try:
        result = sync_index(source_folder, resolve_data_dir(data_dir))
    except SpecError as error:
        print(f"ieee80211-spec: {error}", file=sys.stderr)
        return 2
    if result.state is SyncState.STAMP_FAILED:
        print(f"ieee80211-spec: {result.message}", file=sys.stderr)
        return 2
    if result.message:
        print(result.message)
    return 0


def _use_vector_dir(parser: argparse.ArgumentParser, folder: str | None) -> None:
    """Point this server's searches to the vector folder of --vector-dir (whatever environment the AI tool passes).

    Args:
        parser: The argument parser, to stop with a usage error.
        folder: Value of --vector-dir, or None (then the environment decides, as before).
    """
    if folder is None:
        return
    if folder.startswith("${") or not Path(folder).is_absolute():
        parser.error("--vector-dir must be the absolute path of a folder on this PC.")
    os.environ[VECTOR_DIR_ENV] = folder  # read by vectors.vector_dir() on each search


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
    parser.add_argument("--index-from", metavar="FOLDER",
                        help="serve while copying FOLDER/ieee80211_spec.sqlite in the background when it changed; "
                             f"the data folder is then --data-dir or %%LOCALAPPDATA%%\\{SYNC_DIR_NAME} "
                             f"(${DATA_DIR_ENV} is not used)")
    parser.add_argument("--session-context", action="store_true",
                        help="print the Claude Code SessionStart hook output that adds the plugin's fixed hint to the "
                             "session context, and exit")
    parser.add_argument("--bundled-index", action="store_true",
                        help="for the packaged exe in a plugin: serve the index inside the plugin "
                             "(index\\ieee80211_spec.sqlite next to the folder holding this program), as "
                             "make_bundle.ps1 -WithIndex builds it")
    parser.add_argument("--vector-dir", metavar="FOLDER",
                        help=f"absolute path of the local vector folder for loose candidates after No match (sets "
                             f"${VECTOR_DIR_ENV} for this server; needs the optional vector packages, see README)")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    _use_vector_dir(parser, args.vector_dir)
    if args.session_context:
        print(hook_output())
        return 0
    if args.bundled_index:
        if args.data_dir or args.sync_index is not None or args.index_from is not None:
            parser.error("--bundled-index serves the index inside the plugin: it does not take --data-dir, "
                         "--sync-index or --index-from.")
        args.data_dir = str(Path(sys.executable).resolve().parent.parent)
        bundled = resolve_index_path(args.data_dir)
        if not bundled.exists():
            parser.error(f"--bundled-index: there is no index at {bundled}. Unpack the plugin zip that holds the "
                         "index (...-index.zip) again, or ask the tool maintainer for it (QUICKSTART_zh.md).")
    if args.data_dir and args.data_dir.startswith("${"):
        # Cursor also starts the Claude Code plugin's server, without filling in ${CLAUDE_PLUGIN_DATA}; not starting
        # keeps its unusable tools away from the model there.
        parser.error(f"--data-dir is {args.data_dir}: the AI tool that started this program did not fill in that "
                     "variable. This is the Claude Code plugin's server; in another AI tool, use the ieee80211-spec "
                     "plugin made for that tool (QUICKSTART_zh.md).")
    if (args.sync_index is not None or args.check) and isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    if args.sync_index is not None:
        return _sync_for_hook(args.sync_index, args.data_dir)
    if args.index_from is not None:
        try:
            data_dir = resolve_sync_dir(args.data_dir)
        except SpecError as error:
            print(f"Error: {error}", file=sys.stderr)
            return 2
        index_sync = BackgroundSync(args.index_from, data_dir)
        server = create_server(str(data_dir), index_sync)
        index_sync.start()
        server.run("stdio")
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
