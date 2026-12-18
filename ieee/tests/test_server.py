"""Tests for the MCP server (server.py) on a synthetic index: same text as the CLI, paging, errors and logs."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from mcp import Client, StdioServerParameters
from mcp.server.mcpserver import MCPServer

from ieee80211_spec import cli, server as server_module
from ieee80211_spec.pdf_layout import PageLayout
from ieee80211_spec.render import render_table
from ieee80211_spec.server import create_server
from ieee80211_spec.session_context import SESSION_CONTEXT, hook_output
from ieee80211_spec.store import SpecIndex
from tests.conftest import make_page

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
SECRET = "SECRETTEXT the transmitter shall 77.7"
CURSOR = re.compile(r"cursor (\S+?)\]")
REAL_DATA_DIR = os.environ.get(cli.DATA_DIR_ENV)
# Largest get_table output that both Claude Code 2.1.332 and Codex 0.172.0 passed to the model whole (2026-11-30
# probe); Codex dropped the middle of a 49,632-character table.
CLIENT_TESTED_TABLE_CHARS = 35190


def fake_layouts(_pdf_path: Path) -> Iterator[PageLayout]:
    """Stand in for read_pdf(): nested clauses, a long clause body and a table with a note."""
    yield make_page(10, [(70, "9.1 Alpha rules", True), (90, "alpha text", False)])
    yield make_page(11, [(70, "9.1.1 Alpha one", True), (90, "alpha one text", False)])
    yield make_page(12, [(70, "9.1.2 Alpha two", True), (90, "alpha two text", False)])
    long_body = [(80 + index, f"body line {index:03d} about the spectral mask", False) for index in range(60)]
    yield make_page(13, [(70, "9.2 Mask rules", True), *long_body])
    yield make_page(14, [(70, "9.2.1 Mask detail", True), (90, "detail text", False)])
    yield make_page(15, [(70, "9.3 Values", True), (80, "Table 9-7—Allowed values", True)],
                    tables=[(90, [["Kind", "Limit"], ["spectral A", "–5"]])])


def import_fake(tmp_path: Path, data_dir: Path) -> None:
    """Import one fake PDF into the data folder."""
    pdf_path = tmp_path / "zz.pdf"
    pdf_path.write_bytes(b"%PDF-fake")
    cli.run(["--data-dir", str(data_dir), "import", str(pdf_path)])


@pytest.fixture(name="data_dir")
def fixture_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return a data folder holding the synthetic index; the environment variable is cleared."""
    monkeypatch.delenv(cli.DATA_DIR_ENV, raising=False)
    monkeypatch.setattr(cli, "read_pdf", fake_layouts)
    data_dir = tmp_path / "data"
    import_fake(tmp_path, data_dir)
    return data_dir


def call(mcp_server: MCPServer, name: str, arguments: dict[str, Any] | None = None) -> tuple[str, bool]:
    """Call one tool in-process and return (text, is_error)."""
    async def run() -> tuple[str, bool]:
        async with Client(mcp_server) as client:
            result = await client.call_tool(name, arguments or {})
        return "\n".join(getattr(item, "text", "") for item in result.content), bool(result.is_error)
    return asyncio.run(run())


def ok(mcp_server: MCPServer, name: str, arguments: dict[str, Any] | None = None) -> str:
    """Call one tool and return its text, failing the test on a tool error."""
    text, is_error = call(mcp_server, name, arguments)
    assert not is_error, text
    return text


def run_cli(data_dir: Path, *args: str) -> str:
    """Run the real CLI in a child process and return its stdout."""
    completed = subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "ieee80211_spec.cli", "--data-dir", str(data_dir), *args],
        capture_output=True, text=True, encoding="utf-8", check=True,
        env={**os.environ, "PYTHONPATH": str(SRC_DIR)},
    )
    return completed.stdout.removesuffix("\n")


def test_tools_return_the_cli_text(data_dir: Path) -> None:
    """Each tool returns exactly what the matching CLI command prints."""
    mcp_server = create_server(str(data_dir))
    pairs: list[tuple[str, dict[str, Any], list[str]]] = [
        ("list_specs", {}, ["list-specs"]),
        ("get_toc", {"spec": "11zz"}, ["toc", "11zz", "--max-entries", "250"]),
        ("get_toc", {"spec": "11zz", "clause": "9.1", "depth": 3, "max_entries": 2},
         ["toc", "11zz", "--clause", "9.1", "--depth", "3", "--max-entries", "2"]),
        ("get_clause", {"spec": "11zz", "clause": "9.2", "max_chars": 500},
         ["get-clause", "11zz", "9.2", "--max-chars", "500"]),
        ("get_table", {"spec": "11zz", "table": "9-7"}, ["get-table", "11zz", "9-7"]),
        ("search_spec", {"query": "spectral mask", "limit": 1}, ["search", "spectral", "mask", "--limit", "1"]),
        ("search_spec", {"query": "頻譜遮罩", "limit": 1}, ["search", "頻譜遮罩", "--limit", "1"]),
        ("search_spec", {"query": "頻譜遮罩", "expand": False}, ["search", "頻譜遮罩", "--strict"]),
        ("search_spec", {"query": "遮罩規則", "limit": 2}, ["search", "遮罩規則", "--limit", "2"]),
        ("search_spec", {"query": "遮罩規則", "expand": False}, ["search", "遮罩規則", "--strict"]),
    ]
    for tool, arguments, cli_args in pairs:
        assert ok(mcp_server, tool, arguments) == run_cli(data_dir, *cli_args), tool
    assert "Loose candidates (not evidence)" in ok(mcp_server, "search_spec", {"query": "遮罩規則"})
    assert "Loose candidates" not in ok(mcp_server, "search_spec", {"query": "遮罩規則", "expand": False})


def test_toc_pages_join_to_the_whole_list(data_dir: Path) -> None:
    """Following get_toc cursors returns every clause once, indented as in the full CLI list."""
    mcp_server = create_server(str(data_dir))
    lines: list[str] = []
    arguments: dict[str, Any] = {"spec": "11zz", "max_entries": 2}
    for _ in range(10):
        text = ok(mcp_server, "get_toc", arguments)
        body, _, hint = text.partition("\n\n[Clauses ")
        lines += body.splitlines()
        match = CURSOR.search(hint)
        if not match:
            break
        arguments["cursor"] = match.group(1)
    assert "\n".join(lines) == run_cli(data_dir, "toc", "11zz")
    assert len(lines) == len(set(lines)) == 6


def test_toc_page_limits_characters_and_rejects_foreign_cursors(data_dir: Path) -> None:
    """A page stops at the character budget (one clause at least); a cursor only fits its own list."""
    index = SpecIndex(cli.resolve_index_path(str(data_dir)))
    page = index.toc_page("11zz", max_entries=100, max_chars=1)
    assert len(page.records) == 1 and page.total == 6 and page.next_cursor
    assert page.base_level == 2
    for other in ({"prefix": "9.1"}, {"max_depth": 2}):
        with pytest.raises(cli.SpecError, match="another request"):
            index.toc_page("11zz", cursor=page.next_cursor, **other)
    token = page.next_cursor.split(":")[0]
    with pytest.raises(cli.SpecError, match="out of range"):
        index.toc_page("11zz", cursor=token + ":99")
    for offset in ("²", "1" * 4400, "-1", ""):
        with pytest.raises(cli.SpecError, match="Malformed cursor") as raised:
            index.toc_page("11zz", cursor=f"{token}:{offset}")
        assert offset[:20] not in raised.value.redacted or not offset
    empty = index.toc_page("11zz", prefix="7")
    assert (empty.records, empty.total, empty.next_cursor) == ([], 0, None)


def test_cursors_are_refused_after_a_reimport(data_dir: Path, tmp_path: Path) -> None:
    """Old clause, table-of-contents and search cursors are refused after a re-import, with a fix hint."""
    mcp_server = create_server(str(data_dir))
    requests: dict[str, dict[str, Any]] = {
        "get_clause": {"spec": "11zz", "clause": "9.2", "max_chars": 500},
        "get_toc": {"spec": "11zz", "max_entries": 2},
        "search_spec": {"query": "text", "limit": 1},
    }
    cursors: dict[str, str] = {}
    for tool, arguments in requests.items():
        match = CURSOR.search(ok(mcp_server, tool, arguments))
        assert match, tool
        cursors[tool] = match.group(1)
    import_fake(tmp_path, data_dir)
    for tool, arguments in requests.items():
        cursor = cursors[tool]
        text, is_error = call(mcp_server, tool, {**arguments, "cursor": cursor})
        assert is_error and "Repeat the request without a cursor" in text, tool


def test_errors_are_actionable_and_the_server_keeps_serving(data_dir: Path) -> None:
    """Unknown standard, clause or table, bad cursors and out-of-range sizes give tool errors; the next call works."""
    mcp_server = create_server(str(data_dir))
    failures: list[tuple[str, dict[str, Any], str]] = [
        ("get_clause", {"spec": "11qq", "clause": "9.2"}, "Imported standards: IEEE Std 802.11zz-2030"),
        ("get_clause", {"spec": "11zz", "clause": "9.9"}, "Use toc or search"),
        ("get_table", {"spec": "11zz", "table": "1-1"}, "Use search"),
        ("get_clause", {"spec": "11zz", "clause": "9.2", "cursor": "zz"}, "Malformed cursor"),
        ("get_clause", {"spec": "11zz", "clause": "9.2", "max_chars": 199}, "max_chars"),
        ("get_clause", {"spec": "11zz", "clause": "9.2", "max_chars": 20001}, "max_chars"),
        ("get_toc", {"spec": "11zz", "max_entries": 1001}, "max_entries"),
        ("search_spec", {"query": "?!"}, "at least one word"),
    ]
    for tool, arguments, expected in failures:
        text, is_error = call(mcp_server, tool, arguments)
        assert is_error and expected in text, (tool, arguments, text)
        assert "IEEE Std 802.11zz-2030" in ok(mcp_server, "list_specs")
    assert "clause 9.2 Mask rules" in ok(mcp_server, "get_clause", {"spec": "11zz", "clause": "9.2",
                                                                     "max_chars": 20000})


def test_errors_and_logs_do_not_quote_arguments(
    data_dir: Path, caplog: pytest.LogCaptureFixture, capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch
) -> None:
    """Text passed as an argument never appears in tool errors or in the log, not even at DEBUG level."""
    caplog.set_level(logging.DEBUG)
    mcp_server = create_server(str(data_dir))
    secret_calls: list[tuple[str, dict[str, Any]]] = [
        ("get_clause", {"spec": SECRET, "clause": "9.2"}),
        ("get_clause", {"spec": "11zz", "clause": SECRET}),
        ("get_clause", {"spec": "11zz", "clause": "9.2", "cursor": SECRET}),
        ("get_table", {"spec": "11zz", "table": SECRET}),
        ("get_toc", {"spec": "11zz", "cursor": SECRET}),
        ("search_spec", {"query": SECRET, "cursor": SECRET}),
    ]
    for tool, arguments in secret_calls:
        text, is_error = call(mcp_server, tool, arguments)
        assert is_error and SECRET not in text, (tool, text)
    invalid_calls: list[tuple[dict[str, Any], str]] = [
        ({"spec": "11zz", "clause": [SECRET]}, "clause"),
        ({"spec": "11zz", "clause": {"text": SECRET}}, "clause"),
        ({"spec": "11zz", "clause": "9.2", "max_chars": SECRET}, "max_chars"),
        ({"spec": SECRET}, "clause: Field required"),
    ]
    for arguments, field_hint in invalid_calls:
        text, is_error = call(mcp_server, "get_clause", arguments)
        assert is_error and text.startswith("Invalid arguments for get_clause: ") and field_hint in text, text
        assert SECRET not in text, text

    def crash(*_args: object) -> None:
        raise RuntimeError(SECRET)

    monkeypatch.setattr(SpecIndex, "get_table", crash)
    text, is_error = call(mcp_server, "get_table", {"spec": "11zz", "table": "9-7"})
    assert is_error and "Internal error in get_table (RuntimeError)" in text and SECRET not in text
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert "get_table failed unexpectedly (RuntimeError)" in logged
    assert SECRET not in logged
    output = capfd.readouterr()
    assert SECRET not in output.out + output.err


def test_index_changes_reach_a_running_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A server started before any import tells how to import, then answers once the index exists."""
    monkeypatch.delenv(cli.DATA_DIR_ENV, raising=False)
    monkeypatch.setattr(cli, "read_pdf", fake_layouts)
    text, is_error = call(create_server(None), "list_specs")
    assert is_error and "--data-dir" in text and cli.DATA_DIR_ENV in text
    data_dir = tmp_path / "data"
    mcp_server = create_server(str(data_dir))
    text, is_error = call(mcp_server, "list_specs")
    assert is_error and "Import a PDF first" in text and "setup.ps1 -IndexFrom" in text
    assert "set the plugin's shared index folder" in text
    import_fake(tmp_path, data_dir)
    assert "IEEE Std 802.11zz-2030" in ok(mcp_server, "list_specs")
    monkeypatch.setenv(cli.DATA_DIR_ENV, str(data_dir))
    assert "IEEE Std 802.11zz-2030" in ok(create_server(None), "list_specs")


def test_failed_reimport_keeps_answers_of_a_running_server(data_dir: Path, tmp_path: Path,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    """A refused import leaves the running server's answers and index version unchanged."""
    mcp_server = create_server(str(data_dir))
    before = ok(mcp_server, "get_clause", {"spec": "11zz", "clause": "9.2", "max_chars": 500})

    def headings_missing(_pdf_path: Path) -> Iterator[PageLayout]:
        yield make_page(1, [(70, "plain text", False)])

    monkeypatch.setattr(cli, "read_pdf", headings_missing)
    with pytest.raises(cli.SpecError, match="existing index was not changed"):
        import_fake(tmp_path, data_dir)
    after = ok(mcp_server, "get_clause", {"spec": "11zz", "clause": "9.2", "max_chars": 500})
    assert after == before
    next_cursor = CURSOR.search(before)
    assert next_cursor
    ok(mcp_server, "get_clause", {"spec": "11zz", "clause": "9.2", "max_chars": 500, "cursor": next_cursor.group(1)})


def changed_layouts(pdf_path: Path) -> Iterator[PageLayout]:
    """The fake PDF with another limit in Table 9-7 (a second version of the standard)."""
    for layout in fake_layouts(pdf_path):
        if layout.pdf_page == 15:
            layout = make_page(15, [(70, "9.3 Values", True), (80, "Table 9-7—Allowed values", True)],
                               tables=[(90, [["Kind", "Limit"], ["spectral A", "–6"]])])
        yield layout


def test_import_while_the_index_is_open(data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Re-importing while a reader holds the index: a refusal keeps the old answers and cursors; success shows the
    new version and refuses old cursors."""
    mcp_server = create_server(str(data_dir))
    before = ok(mcp_server, "get_table", {"spec": "11zz", "table": "9-7"})
    clause_args: dict[str, Any] = {"spec": "11zz", "clause": "9.2", "max_chars": 500}
    old_cursor = CURSOR.search(ok(mcp_server, "get_clause", clause_args))
    assert old_cursor and "| spectral A | –5 |" in before
    monkeypatch.setattr(cli, "read_pdf", changed_layouts)
    index_file = cli.resolve_index_path(str(data_dir))
    with closing(sqlite3.connect(f"{index_file.as_uri()}?mode=ro", uri=True)) as reader:
        reader.execute("SELECT count(*) FROM clauses").fetchone()
        try:
            import_fake(tmp_path, data_dir)
            refused = False
        except cli.SpecError as error:
            assert "in use" in str(error)
            refused = True
    after = ok(mcp_server, "get_table", {"spec": "11zz", "table": "9-7"})
    text, is_error = call(mcp_server, "get_clause", {**clause_args, "cursor": old_cursor.group(1)})
    if refused:
        assert after == before and not is_error
    else:
        assert "| spectral A | –6 |" in after and is_error and "without a cursor" in text


def test_tools_are_read_only_and_described() -> None:
    """The five tools are listed with read-only annotations and the server carries the answering rules."""
    async def run() -> list[Any]:
        async with Client(create_server(None)) as client:
            return (await client.list_tools()).tools
    tools = asyncio.run(run())
    assert sorted(tool.name for tool in tools) == ["get_clause", "get_table", "get_toc", "list_specs", "search_spec"]
    for tool in tools:
        assert tool.description and tool.annotations.read_only_hint and not tool.annotations.destructive_hint
    assert "No match does not show" in server_module.AGENT_RULES
    assert "redrawn from the text, not the IEEE figure" in server_module.AGENT_RULES
    rules = " ".join(server_module.AGENT_RULES.split())
    assert "do not infer from another mode's table when that mode has its own" in rules
    assert '"subcarrier allocation"' in rules and "OFDMA or non-OFDMA" in rules
    search_tool = next(tool for tool in tools if tool.name == "search_spec")
    assert "column definitions" in (search_tool.description or "")


def test_stdio_server_runs_as_a_child_process(data_dir: Path, capfd: pytest.CaptureFixture[str]) -> None:
    """The server started with python -m speaks MCP on stdio and keeps arguments out of its stderr."""
    parameters = StdioServerParameters(
        command=sys.executable, args=["-X", "utf8", "-m", "ieee80211_spec.server", "--data-dir", str(data_dir)],
        env={"PYTHONPATH": str(SRC_DIR)},
    )

    async def run() -> tuple[list[str], str, list[tuple[bool, str]]]:
        async with Client(parameters) as client:
            names = sorted(tool.name for tool in (await client.list_tools()).tools)
            specs = await client.call_tool("list_specs", {})
            failures = [await client.call_tool("get_clause", {"spec": "11zz", "clause": SECRET}),
                        await client.call_tool("get_clause", {"spec": "11zz", "clause": [SECRET]})]
        return (names, getattr(specs.content[0], "text", ""),
                [(bool(result.is_error), getattr(result.content[0], "text", "")) for result in failures])

    names, specs_text, failures = asyncio.run(run())
    assert len(names) == 5 and "IEEE Std 802.11zz-2030" in specs_text
    assert all(is_error and SECRET not in text for is_error, text in failures), failures
    assert SECRET not in capfd.readouterr().err


@pytest.mark.skipif(not REAL_DATA_DIR, reason=f"set {cli.DATA_DIR_ENV} to check the tables of your index")
def test_real_tables_fit_the_client_tested_size() -> None:
    """Every table of the imported standards is returned in one piece no larger than the size the clients passed."""
    index = SpecIndex(cli.resolve_index_path(REAL_DATA_DIR))
    sizes: dict[str, int] = {}
    for spec in index.list_specs():
        with closing(sqlite3.connect(f"{cli.resolve_index_path(REAL_DATA_DIR).as_uri()}?mode=ro", uri=True)) as db:
            table_ids = [row[0] for row in db.execute("SELECT table_id FROM spec_tables WHERE doc_id = ?",
                                                      (spec.doc_id,))]
        for table_id in table_ids:
            sizes[f"{spec.doc_id} {table_id}"] = len(render_table(index.get_table(spec.doc_id, table_id)))
    too_large = {name: size for name, size in sizes.items() if size > CLIENT_TESTED_TABLE_CHARS}
    assert sizes and not too_large, f"add table paging to get_table: {too_large}"


def test_check_option_lists_specs_without_serving(data_dir: Path, tmp_path: Path,
                                                  capsys: pytest.CaptureFixture[str]) -> None:
    """--check prints what list_specs returns and exits; without an index it explains how to import."""
    assert server_module.main(["--check", "--data-dir", str(data_dir)]) == 0
    assert "IEEE Std 802.11zz-2030" in capsys.readouterr().out
    assert server_module.main(["--check", "--data-dir", str(tmp_path / "empty")]) == 2
    assert "Import a PDF first" in capsys.readouterr().err



def test_session_context_option_prints_the_hook_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                       capsys: pytest.CaptureFixture[str]) -> None:
    """--session-context prints only the SessionStart context, grants nothing and creates nothing."""
    monkeypatch.chdir(tmp_path)
    assert server_module.main(["--session-context"]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert json.loads(captured.out) == {"hookSpecificOutput": {
        "hookEventName": "SessionStart", "additionalContext": SESSION_CONTEXT}}
    assert not list(tmp_path.iterdir())



def test_packaged_entry_prints_the_session_context_without_the_mcp_library() -> None:
    """The exe's entry point answers the hook at every session start without the slow MCP library import."""
    entry = Path(__file__).resolve().parents[1] / "packaging" / "server_entry.py"
    code = ("import runpy, sys\n"
            "sys.argv = [sys.argv[1], '--session-context']\n"
            "try:\n"
            "    runpy.run_path(sys.argv[0], run_name='__main__')\n"
            "except SystemExit as stop:\n"
            "    print(stop.code, 'mcp' in sys.modules, file=sys.stderr)\n")
    completed = subprocess.run([sys.executable, "-c", code, str(entry)], capture_output=True, text=True, check=False,
                               env={**os.environ, "PYTHONPATH": str(SRC_DIR)})
    assert completed.stderr.split() == ["0", "False"]
    assert completed.stdout.strip() == hook_output()


def test_claude_plugin_hooks_add_the_session_context() -> None:
    """The Claude Code plugin template runs the plugin's own exe (exec form, no shell) for the session context."""
    hooks_file = Path(__file__).resolve().parents[1] / "plugin/claude/plugins/ieee80211-spec/hooks/hooks.json"
    commands = [hook for entry in json.loads(hooks_file.read_text(encoding="utf-8"))["hooks"]["SessionStart"]
                for hook in entry["hooks"]]
    assert {"type": "command", "command": "${CLAUDE_PLUGIN_ROOT}/ieee80211-spec-mcp/ieee80211-spec-mcp.exe",
            "args": ["--session-context"], "timeout": 30} in commands


def test_bad_server_arguments_write_nothing_to_stdout() -> None:
    """A start-up error goes to stderr only, so stdout stays reserved for the protocol."""
    completed = subprocess.run(
        [sys.executable, "-m", "ieee80211_spec.server", "--no-such-option"], capture_output=True, text=True,
        check=False, env={**os.environ, "PYTHONPATH": str(SRC_DIR)},
    )
    assert completed.returncode == 2 and completed.stdout == "" and "--no-such-option" in completed.stderr


@pytest.mark.parametrize("arguments", [
    ["--data-dir", "${CLAUDE_PLUGIN_DATA}"],
    ["--sync-index", "${user_config.index_folder}", "--data-dir", "${CLAUDE_PLUGIN_DATA}"],
])
def test_unfilled_plugin_variable_stops_the_server(arguments: list[str], tmp_path: Path,
                                                   monkeypatch: pytest.MonkeyPatch,
                                                   capsys: pytest.CaptureFixture[str]) -> None:
    """Another AI tool starting the Claude Code plugin without filling in its variables gets no server and no folder."""
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as stopped:
        server_module.main(arguments)
    assert stopped.value.code == 2
    assert "did not fill in" in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


def test_vector_dir_argument_sets_the_folder_for_this_server(data_dir: Path, tmp_path: Path,
                                                            monkeypatch: pytest.MonkeyPatch,
                                                            capsys: pytest.CaptureFixture[str]) -> None:
    """--vector-dir takes an absolute path only and points this server's searches to it, not depending on the
    environment the AI tool starts it with."""
    monkeypatch.setenv(server_module.VECTOR_DIR_ENV, "set by the AI tool")  # restored after the test
    for wrong in ("vectors", "${CLAUDE_PLUGIN_DATA}"):
        with pytest.raises(SystemExit) as stopped:
            server_module.main(["--vector-dir", wrong, "--check", "--data-dir", str(data_dir)])
        assert stopped.value.code == 2 and "absolute path" in capsys.readouterr().err
    assert os.environ[server_module.VECTOR_DIR_ENV] == "set by the AI tool"
    folder = str(tmp_path / "vectors")
    assert server_module.main(["--vector-dir", folder, "--check", "--data-dir", str(data_dir)]) == 0
    assert os.environ[server_module.VECTOR_DIR_ENV] == folder


def test_bundled_index_is_found_next_to_the_program(data_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    """--bundled-index serves <plugin>/index next to the program's folder, whatever folder the AI tool starts it in."""
    plugin = tmp_path / "plugin"
    (plugin / "ieee80211-spec-mcp").mkdir(parents=True)
    shutil.copytree(data_dir / "index", plugin / "index")
    monkeypatch.setattr(sys, "executable", str(plugin / "ieee80211-spec-mcp" / "ieee80211-spec-mcp.exe"))
    monkeypatch.chdir(data_dir)
    assert server_module.main(["--bundled-index", "--check"]) == 0
    assert "IEEE Std 802.11zz-2030" in capsys.readouterr().out


@pytest.mark.parametrize(("arguments", "message"), [
    (["--bundled-index"], "Unpack the plugin zip that holds the index"),
    (["--bundled-index", "--data-dir", "elsewhere"], "does not take"),
    (["--bundled-index", "--index-from", "elsewhere"], "does not take"),
    (["--bundled-index", "--sync-index", "elsewhere"], "does not take"),
])
def test_bundled_index_must_be_the_only_source(arguments: list[str], message: str, tmp_path: Path,
                                               monkeypatch: pytest.MonkeyPatch,
                                               capsys: pytest.CaptureFixture[str]) -> None:
    """A plugin without its index, or a second index source, stops the server at once and creates nothing."""
    monkeypatch.setattr(sys, "executable", str(tmp_path / "plugin" / "ieee80211-spec-mcp" / "ieee80211-spec-mcp.exe"))
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as stopped:
        server_module.main(arguments)
    assert stopped.value.code == 2
    assert message in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


def test_rules_require_reading_and_the_general_rule() -> None:
    """The shared rules ask for a read clause or table, one short-topic retry, and the general rule with its
    exceptions; the plugin guide says the same."""
    rules = " ".join(server_module.AGENT_RULES.split())
    assert "Answer only after reading at least one clause or table" in rules
    assert "say the answer is unverified, not that the standard has no rule" in rules
    assert "give the general rule first, then each exception with its condition" in rules
    skill = Path(__file__).parents[1] / "plugin/claude/plugins/ieee80211-spec/skills/ieee80211-spec/SKILL.md"
    guide = " ".join(skill.read_text(encoding="utf-8").split())
    assert "say the answer is unverified" in guide and "give the general rule first" in guide
