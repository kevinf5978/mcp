"""SQLite index of imported standards: atomic, exclusive rebuild and read-only queries.

The index is one SQLite file in the user's data folder. An import takes an exclusive lock file, writes a complete
new index next to the old one and replaces it only after a successful commit, so a failed import leaves the
previous index usable and two imports cannot overwrite each other's results. Queries open a short-lived
read-only connection per call; everything one answer needs (text and index version) is read on one connection.
Paging cursors are bound to the index version and to the clause or search they came from.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from ieee80211_spec import terms

if TYPE_CHECKING:
    from ieee80211_spec.document import SpecDocument

LOGGER = logging.getLogger(__name__)
SCHEMA_VERSION = "3"
DAMAGED_CODES = {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB}
MAX_SEARCH_LIMIT = 50
MIN_PAGE_CHARS = 200
TOC_PAGE_ENTRIES = 250
TOC_PAGE_CHARS = 20000
# Upper bound of what render_toc() adds to a clause line besides its number, title and indent (page span, spaces).
TOC_LINE_EXTRA = 60
SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE specs(doc_id TEXT PRIMARY KEY, file_name TEXT NOT NULL, file_sha256 TEXT NOT NULL,
    page_count INTEGER NOT NULL, clause_count INTEGER NOT NULL, table_count INTEGER NOT NULL,
    duplicate_headings INTEGER NOT NULL, untitled_table_regions INTEGER NOT NULL, imported_at TEXT NOT NULL);
CREATE TABLE clauses(doc_id TEXT NOT NULL, clause_id TEXT NOT NULL, seq INTEGER NOT NULL, title TEXT NOT NULL,
    level INTEGER NOT NULL, pdf_pages TEXT NOT NULL, printed_pages TEXT NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY(doc_id, clause_id));
CREATE TABLE spec_tables(doc_id TEXT NOT NULL, table_id TEXT NOT NULL, seq INTEGER NOT NULL, title TEXT NOT NULL,
    clause_id TEXT NOT NULL, pdf_pages TEXT NOT NULL, printed_pages TEXT NOT NULL, rows TEXT NOT NULL,
    notes TEXT NOT NULL, PRIMARY KEY(doc_id, table_id));
CREATE VIRTUAL TABLE search_fts USING fts5(doc_id UNINDEXED, kind UNINDEXED, ref UNINDEXED, title, body,
    tokenize='unicode61 remove_diacritics 2');
"""


class SpecError(Exception):
    """User-facing error: the message says what is wrong and how to fix it.

    Attributes:
        redacted: The same message without the values the caller typed (clause number, table number, standard name,
            cursor), for outputs that are logged, such as MCP tool errors: a caller may pass standard text as an
            argument by mistake.
    """

    def __init__(self, message: str, redacted: str | None = None) -> None:
        """Create the error.

        Args:
            message: Full message (may quote the caller's values).
            redacted: Message without the caller's values; None when the message quotes none.
        """
        super().__init__(message)
        self.redacted = message if redacted is None else redacted


@dataclass(frozen=True)
class ImportedSpec:
    """A parsed standard together with the file it came from.

    Attributes:
        document: Parsed clauses and tables.
        file_name: Base name of the source PDF.
        file_sha256: SHA-256 of the source PDF (traces which download was imported).
    """

    document: SpecDocument
    file_name: str
    file_sha256: str


@dataclass(frozen=True)
class SpecInfo:
    """Summary of one imported standard."""

    doc_id: str
    file_name: str
    file_sha256: str
    page_count: int
    clause_count: int
    table_count: int
    duplicate_headings: int
    untitled_table_regions: int
    imported_at: str


@dataclass(frozen=True)
class ClauseRecord:
    """One clause as stored in the index (body empty in table-of-contents results).

    Attributes:
        index_version: Version of the index the record was read from.
        other_occurrences: Other clauses the standard numbers alike ("8.3.5.17#2", ...), in document order
            (filled by get_clause only).
    """

    doc_id: str
    clause_id: str
    title: str
    level: int
    pdf_pages: list[int]
    printed_pages: list[str | None]
    body: str
    index_version: str
    other_occurrences: tuple[str, ...] = ()


@dataclass(frozen=True)
class TableRecord:
    """One table as stored in the index.

    Attributes:
        notes: NOTE lines and lettered footnotes ("^(a) ...") printed right below the table.
        other_occurrences: Other tables of the standard with the same number ("27-56#2", ...), in document order.
    """

    doc_id: str
    table_id: str
    title: str
    clause_id: str
    pdf_pages: list[int]
    printed_pages: list[str | None]
    rows: list[list[str]]
    notes: list[str]
    other_occurrences: list[str]


@dataclass(frozen=True)
class TocPage:
    """One page of a clause list.

    Attributes:
        records: Clauses on this page, in document order, with empty bodies.
        base_level: Smallest level in the whole list (not only this page), so every page indents alike.
        first_number: Position of the first clause on this page in the whole list (1-based).
        total: Number of clauses in the whole list.
        next_cursor: Cursor for the next page, or None when this is the last page.
    """

    records: list[ClauseRecord]
    base_level: int
    first_number: int
    total: int
    next_cursor: str | None


@dataclass(frozen=True)
class SearchHit:
    """One search result.

    Attributes:
        doc_id: Standard the hit is in.
        kind: "clause" or "table".
        ref: Clause number or table number.
        title: Clause or table title.
        snippet: Matching text excerpt with the matched words marked «like this».
    """

    doc_id: str
    kind: str
    ref: str
    title: str
    snippet: str


@dataclass(frozen=True)
class SearchPage:
    """One page of search results.

    Attributes:
        hits: Hits on this page, best first.
        first_number: Rank of the first hit (1-based).
        next_cursor: Cursor for the next page, or None when there are no more hits.
        notes: How known terms were expanded (terms.Expansion.notes); empty for a search of the words as typed.
    """

    hits: list[SearchHit]
    first_number: int
    next_cursor: str | None
    notes: tuple[str, ...] = ()


def remove_leftover(path: Path) -> bool:
    """Delete a temporary or lock file without hiding an error that is already being raised.

    Args:
        path: File to delete (missing is fine).

    Returns:
        True when the file is gone, False when it could not be deleted (a warning names it).
    """
    try:
        path.unlink(missing_ok=True)
    except OSError as error:
        LOGGER.warning("Could not delete %s (%s); delete it by hand.", path, error.strerror)
        return False
    return True


def create_lock(lock_path: Path) -> None:
    """Create the import lock file "<index>.lock" holding this process id.

    Args:
        lock_path: Lock file path.

    Raises:
        FileExistsError: When another process holds the lock.
        SpecError: When the lock cannot be created or written (nothing is left behind).
    """
    try:
        descriptor = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise
    except OSError as error:
        raise SpecError(f"Cannot create the index lock {lock_path}: {error.strerror}. "
                        "Check that the data folder is writable.") from error
    try:
        try:
            os.write(descriptor, str(os.getpid()).encode("ascii"))
        finally:
            os.close(descriptor)
    except OSError as error:
        remove_leftover(lock_path)
        raise SpecError(f"Cannot write the index lock {lock_path}: {error.strerror}.") from error


@contextmanager
def _import_lock(db_path: Path) -> Iterator[None]:
    """Hold an exclusive lock file for the duration of an import.

    Args:
        db_path: Index file path; the lock is "<index>.lock" next to it.

    Yields:
        Nothing; the lock is released (file removed) on exit.

    Raises:
        SpecError: When another import holds the lock, the lock cannot be created or written, or (after an
            otherwise successful import) the lock cannot be removed.
    """
    lock_path = db_path.with_name(f"{db_path.name}.lock")
    try:
        create_lock(lock_path)
    except FileExistsError as error:
        raise SpecError(
            f"Another import is running (lock file {lock_path}). Wait for it to finish; if no import is running, "
            "delete the lock file and import again."
        ) from error
    try:
        yield
    except BaseException:
        remove_leftover(lock_path)
        raise
    if not remove_leftover(lock_path):
        raise SpecError(f"The import finished, but the lock file {lock_path} could not be removed. "
                        "Delete it before the next import.")


def import_documents(db_path: Path, imports: list[ImportedSpec]) -> str:
    """Add or replace standards in the index atomically and exclusively.

    The existing index (if any) is copied to a temporary file, the given standards replace their old rows, and the
    temporary file replaces the index only after a successful commit. A lock file keeps concurrent imports out.

    Args:
        db_path: Index file path (its folder is created when missing).
        imports: Parsed standards to add; an existing standard with the same doc_id is replaced.

    Returns:
        The new index version (changes on every successful import).

    Raises:
        SpecError: When another import is running, the folder cannot be written, the existing index has another
            schema version or is damaged, or the index file cannot be replaced because it is in use.
    """
    try:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise SpecError(f"Cannot create the data folder {db_path.parent}: {error.strerror}.") from error
    temp_path = db_path.with_name(f"{db_path.name}.tmp-{uuid.uuid4().hex}")
    index_version = uuid.uuid4().hex
    with _import_lock(db_path):
        had_index = db_path.exists()
        try:
            if had_index:
                shutil.copy2(db_path, temp_path)
            with closing(sqlite3.connect(temp_path)) as connection:
                try:
                    _ensure_schema(connection, db_path)
                except sqlite3.DatabaseError as error:
                    # Only corruption codes mean the old index is damaged; I/O, busy or full errors are reported
                    # below as a failed write that left the old index unchanged.
                    if not had_index or (getattr(error, "sqlite_errorcode", 0) & 0xFF) not in DAMAGED_CODES:
                        raise
                    raise SpecError(f"The existing index {db_path} is damaged ({error.sqlite_errorname}). "
                                    "Delete it and import again.") from error
                imported_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
                for item in imports:
                    _replace_document(connection, item, imported_at)
                connection.execute("INSERT OR REPLACE INTO meta VALUES('index_version', ?)", (index_version,))
                connection.commit()
            os.replace(temp_path, db_path)
        except PermissionError as error:
            raise SpecError(
                f"Cannot write or replace the index file {db_path}: it is in use or the folder is read-only. "
                "Close programs using it (for example a running MCP server) and import again."
            ) from error
        except sqlite3.DatabaseError as error:
            raise SpecError(
                f"Writing the new index failed ({type(error).__name__}); the existing index was not changed. "
                "Check free disk space in the data folder and import again."
            ) from error
        except OSError as error:
            raise SpecError(f"Cannot write the index in {db_path.parent}: {error.strerror}. "
                            "The existing index was not changed.") from error
        finally:
            remove_leftover(temp_path)
    return index_version


def _ensure_schema(connection: sqlite3.Connection, db_path: Path) -> None:
    """Create the schema in an empty database or check the version of an existing one.

    Args:
        connection: Open connection to the temporary index copy.
        db_path: Real index path (for the error message).

    Raises:
        SpecError: When an existing index has another schema version.
    """
    has_meta = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone()
    if not has_meta:
        connection.executescript(SCHEMA)
        connection.execute("INSERT INTO meta VALUES('schema_version', ?)", (SCHEMA_VERSION,))
        return
    _check_schema_version(connection, db_path)


def _check_schema_version(connection: sqlite3.Connection, db_path: Path) -> None:
    """Reject an index written by another version of this tool.

    Args:
        connection: Open connection to the index.
        db_path: Index path (for the error message).

    Raises:
        SpecError: When the schema version differs.
    """
    row = connection.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if not row or row[0] != SCHEMA_VERSION:
        raise SpecError(
            f"The index {db_path} was built by another version of this tool. Delete it and import the PDFs again."
        )


def _replace_document(connection: sqlite3.Connection, item: ImportedSpec, imported_at: str) -> None:
    """Delete one standard's rows and insert the new ones.

    Args:
        connection: Open connection to the temporary index copy.
        item: Parsed standard to store.
        imported_at: ISO timestamp of this import.
    """
    # Imported here: the document module loads the PDF reader, which read-only users (the MCP server) do not need.
    from ieee80211_spec.document import FIGURE_MARKER_START  # pylint: disable=import-outside-toplevel

    document = item.document
    for table_name in ("specs", "clauses", "spec_tables", "search_fts"):
        connection.execute(f"DELETE FROM {table_name} WHERE doc_id = ?", (document.doc_id,))
    connection.execute(
        "INSERT INTO specs VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (document.doc_id, item.file_name, item.file_sha256, document.page_count, len(document.clauses),
         len(document.tables), document.duplicate_headings, document.untitled_table_regions, imported_at),
    )
    for seq, clause in enumerate(document.clauses):
        body = "\n".join(clause.body)
        connection.execute(
            "INSERT INTO clauses VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
            (document.doc_id, clause.clause_id, seq, clause.title, clause.level, json.dumps(clause.pdf_pages),
             json.dumps(clause.printed_pages), body),
        )
        searchable = "\n".join(line for line in clause.body if not line.startswith(FIGURE_MARKER_START))
        connection.execute(
            "INSERT INTO search_fts VALUES(?, 'clause', ?, ?, ?)",
            (document.doc_id, clause.clause_id, f"{clause.clause_id} {clause.title}", searchable),
        )
    for seq, table in enumerate(document.tables):
        connection.execute(
            "INSERT INTO spec_tables VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (document.doc_id, table.table_id, seq, table.title, table.clause_id, json.dumps(table.pdf_pages),
             json.dumps(table.printed_pages), json.dumps([list(row) for row in table.rows]), json.dumps(table.notes)),
        )
        connection.execute(
            "INSERT INTO search_fts VALUES(?, 'table', ?, ?, ?)",
            (document.doc_id, table.table_id, f"Table {table.table_id} {table.title}",
             "\n".join([" | ".join(row) for row in table.rows] + table.notes)),
        )


def build_fts_query(query: str) -> str:
    """Turn free text into an FTS5 query that requires every word.

    Each word is quoted so that FTS5 operators typed by the user are treated as plain words. Words split at
    punctuation the same way the index does, so "802.11ax" matches the adjacent words "802" "11ax".

    Args:
        query: Search words, for example "EVM 1024-QAM".

    Returns:
        FTS5 query text.

    Raises:
        SpecError: When the query contains no word characters.
    """
    words = re.findall(r"\w+", query)
    if not words:
        raise SpecError("The search needs at least one word, for example: search \"transmit spectral mask\".")
    return " ".join(f'"{word}"' for word in words)


def search_query(query: str, expand: bool) -> tuple[str, tuple[str, ...]]:
    """Turn free text into the FTS5 query of a search, with known terms expanded on request.

    Args:
        query: Search words as typed.
        expand: Expand known terms (terms.expand_query()); a query without one gives the same text as without.

    Returns:
        (FTS5 query text, expansion notes; no notes when nothing was expanded).

    Raises:
        SpecError: When the query contains no word characters, or the term file cannot be used (the message says to
            correct it or to search the words as typed; it quotes no query text).
    """
    if expand:
        try:
            expansion = terms.expand_query(query)
        except terms.TermsError as error:
            raise SpecError(f"The search term file {terms.TERMS_FILE} {error}. Correct the file, or search the words "
                            "as typed: CLI search --strict, MCP search_spec with expand false.") from None
        if expansion:
            return expansion.fts_query, expansion.notes
    return build_fts_query(query), ()


def _hits(connection: sqlite3.Connection, fts_query: str, doc_id: str, count: int, offset: int) -> list[SearchHit]:
    """Run one FTS5 query: BM25 with titles weighted higher, stable tie order.

    Args:
        connection: Open connection.
        fts_query: FTS5 query text.
        doc_id: Full designation to restrict to, or "".
        count: Maximum rows.
        offset: Rows to skip.

    Returns:
        Hits, best first.
    """
    sql = (
        "SELECT doc_id, kind, ref, title, snippet(search_fts, 4, '«', '»', ' … ', 24) FROM search_fts "
        "WHERE search_fts MATCH ?"
    )
    params: list[object] = [fts_query]
    if doc_id:
        sql += " AND doc_id = ?"
        params.append(doc_id)
    sql += " ORDER BY bm25(search_fts, 0, 0, 0, 4.0, 1.0), doc_id, kind, ref LIMIT ? OFFSET ?"
    rows = connection.execute(sql, [*params, count, offset]).fetchall()
    # The title column carries the clause / table number for ranking; strip it for display.
    return [SearchHit(hit_doc, kind, ref, title.removeprefix(f"Table {ref} ").removeprefix(f"{ref} "), snippet)
            for hit_doc, kind, ref, title, snippet in rows]


def _scope_token(*parts: str) -> str:
    """Return a short token identifying what a cursor belongs to.

    Args:
        parts: Index version and the clause or query identity.

    Returns:
        16 hex characters.
    """
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:16]


def _cursor_offset(cursor: str | None, token: str, limit: int) -> int:
    """Validate a cursor against its scope and return its offset.

    Args:
        cursor: Cursor text "<token>:<offset>", or None for the start.
        token: Expected scope token.
        limit: Largest valid offset.

    Returns:
        The offset (0 without a cursor).

    Raises:
        SpecError: When the cursor is malformed, belongs to another request or an older index, or is out of range.
    """
    if not cursor:
        return 0
    cursor_token, _, raw_offset = cursor.partition(":")
    if not (raw_offset.isascii() and raw_offset.isdigit()) or len(raw_offset) > 18:
        raise SpecError(f"Malformed cursor '{cursor}'. Repeat the request without a cursor.",
                        "Malformed cursor. Repeat the request without a cursor.")
    if cursor_token != token:
        raise SpecError(
            "This cursor belongs to another request, or the index changed since it was issued. "
            "Repeat the request without a cursor."
        )
    offset = int(raw_offset)
    if offset > limit:
        raise SpecError(f"Cursor offset {offset} is out of range. Repeat the request without a cursor.")
    return offset


def page_text(record: ClauseRecord, cursor: str | None, max_chars: int) -> tuple[str, str | None]:
    """Cut one part of a clause body and return the cursor for the next part.

    The cursor is bound to the index version, the standard and the clause, so it cannot be used on another
    clause or after a re-import. Parts end at a line break when possible, so following the cursors returns every
    line exactly once.

    Args:
        record: Clause read by SpecIndex.get_clause() (carries the index version it was read from).
        cursor: Cursor from the previous part, or None for the first part.
        max_chars: Maximum characters in this part (at least 200).

    Returns:
        (part text, next cursor or None when this is the last part).

    Raises:
        SpecError: When the cursor is malformed, out of range, or belongs to another clause or index version.
    """
    text = record.body
    token = _scope_token(record.index_version, record.doc_id, record.clause_id)
    offset = _cursor_offset(cursor, token, len(text))
    end = offset + max(MIN_PAGE_CHARS, max_chars)
    if end >= len(text):
        return text[offset:], None
    newline = text.rfind("\n", offset, end)
    if newline > offset:
        end = newline + 1
    return text[offset:end], f"{token}:{end}"


class SpecIndex:
    """Read-only queries on the index file."""

    def __init__(self, db_path: Path) -> None:
        """Bind to an index file and check that this tool can read it.

        Args:
            db_path: Index file path (relative paths are resolved against the current folder).

        Raises:
            SpecError: When the index does not exist, is damaged, or was built by another version of this tool.
        """
        self._db_path = db_path.resolve()
        if not self._db_path.exists():
            raise SpecError(
                f"No index at {self._db_path}. Import a PDF first: ieee80211-spec import <file.pdf>. "
                "Or copy in a shared index: setup.ps1 -IndexFrom <folder>, or with the Claude Code plugin, set the "
                "plugin's shared index folder (/plugin, Configure options) and start a new session."
            )
        with self._connect() as connection:
            _check_schema_version(connection, self._db_path)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Open a short-lived read-only connection; database errors become SpecError.

        Yields:
            SQLite connection to the index.

        Raises:
            SpecError: When the index file is damaged or unreadable.
        """
        try:
            connection = sqlite3.connect(f"{self._db_path.as_uri()}?mode=ro", uri=True)
        except sqlite3.Error as error:
            raise SpecError(f"Cannot open the index {self._db_path} ({type(error).__name__}).") from error
        try:
            yield connection
        except sqlite3.DatabaseError as error:
            raise SpecError(
                f"The index {self._db_path} is damaged or unreadable ({type(error).__name__}). "
                "Delete it and import the PDFs again."
            ) from error
        finally:
            connection.close()

    @staticmethod
    def _version(connection: sqlite3.Connection) -> str:
        """Read the index version on an open connection.

        Args:
            connection: Open connection.

        Returns:
            The index version ("" when missing).
        """
        row = connection.execute("SELECT value FROM meta WHERE key='index_version'").fetchone()
        return str(row[0]) if row else ""

    def list_specs(self) -> list[SpecInfo]:
        """Return the imported standards, sorted by designation."""
        with self._connect() as connection:
            rows = connection.execute("SELECT * FROM specs ORDER BY doc_id").fetchall()
        return [SpecInfo(*row) for row in rows]

    def resolve_doc_id(self, value: str) -> str:
        """Map a user-typed standard name to an imported designation.

        Accepts the exact designation or a unique case-insensitive part of it, for example "802.11be-2024" or
        "11be".

        Args:
            value: Standard name as typed.

        Returns:
            The imported designation.

        Raises:
            SpecError: When the name is empty, or nothing or more than one standard matches.
        """
        wanted = value.strip()
        doc_ids = [spec.doc_id for spec in self.list_specs()]
        available = ", ".join(doc_ids) or "none"
        if not wanted:
            raise SpecError(f"Give the standard name, for example 802.11-2024. Imported standards: {available}.")
        if wanted in doc_ids:
            return wanted
        matches = [doc_id for doc_id in doc_ids if wanted.lower() in doc_id.lower()]
        if len(matches) == 1:
            return matches[0]
        reason = "matches several standards" if matches else "is not imported"
        raise SpecError(f"'{wanted}' {reason}. Imported standards: {available}.",
                        f"The standard name given {reason}. Imported standards: {available}.")

    def toc(self, doc_id: str, prefix: str | None = None, max_depth: int | None = None) -> list[ClauseRecord]:
        """Return the clause list of a standard (bodies left empty).

        Args:
            doc_id: Standard designation (or a unique part of it).
            prefix: Only clauses equal to or under this number, for example "27.3.21" (every occurrence of a number
                the standard uses twice, each followed by its own subclauses), or one occurrence such as "8.3.5.17#2"
                (that clause and the subclauses printed after it, up to the next clause outside it).
            max_depth: Only clauses with at most this many number parts.

        Returns:
            Clause records in document order, with empty bodies.
        """
        return self._toc(self.resolve_doc_id(doc_id), prefix, max_depth)[1]

    # pylint: disable-next=too-many-arguments
    def toc_page(self, doc_id: str, prefix: str | None = None, max_depth: int | None = None, *,
                 cursor: str | None = None, max_entries: int = 250, max_chars: int = 20000) -> TocPage:
        """Return one page of the clause list of a standard.

        The cursor is bound to the index version, the standard, the prefix and the depth, so it cannot be used on
        another list or after a re-import. Following the cursors returns every clause of toc() exactly once.

        Args:
            doc_id: Standard designation (or a unique part of it).
            prefix: As for toc().
            max_depth: As for toc().
            cursor: Cursor from the previous page, or None for the first page.
            max_entries: Maximum clauses per page (at least 1).
            max_chars: Approximate maximum characters of the rendered page; a page holds at least one clause.

        Returns:
            The page.

        Raises:
            SpecError: For an unknown standard, or a cursor that is malformed, out of range, or belongs to another
                list or index version.
        """
        resolved = self.resolve_doc_id(doc_id)
        version, records = self._toc(resolved, prefix, max_depth)
        token = _scope_token(version, resolved, prefix or "", "" if max_depth is None else str(max_depth))
        offset = _cursor_offset(cursor, token, len(records))
        end, used = offset, 0
        while end < len(records) and end - offset < max(1, max_entries):
            record = records[end]
            size = TOC_LINE_EXTRA + len(record.clause_id) + len(record.title) + 2 * record.level
            if end > offset and used + size > max_chars:
                break
            used += size
            end += 1
        base_level = min((record.level for record in records), default=0)
        next_cursor = f"{token}:{end}" if end < len(records) else None
        return TocPage(records[offset:end], base_level, offset + 1, len(records), next_cursor)

    def _toc(self, resolved: str, prefix: str | None, max_depth: int | None) -> tuple[str, list[ClauseRecord]]:
        """Read the index version and the filtered clause list on one connection.

        Args:
            resolved: Imported designation.
            prefix: As for toc().
            max_depth: As for toc().

        Returns:
            (index version, clause records in document order with empty bodies).
        """
        with self._connect() as connection:
            version = self._version(connection)
            rows = connection.execute(
                "SELECT clause_id, title, level, pdf_pages, printed_pages FROM clauses WHERE doc_id = ? ORDER BY seq",
                (resolved,),
            ).fetchall()
        number = prefix.split("#")[0] if prefix else ""
        inside = prefix is None or "#" not in prefix
        records = []
        for clause_id, title, level, pdf_pages, printed_pages in rows:
            base = clause_id.split("#")[0]
            if prefix and "#" in prefix:
                # one occurrence: start at it, keep its subclauses, stop at the next clause outside it
                if clause_id == prefix:
                    inside = True
                elif inside and not base.startswith(number + "."):
                    break
                if not inside:
                    continue
            elif prefix and base != number and not base.startswith(number + "."):
                continue
            if max_depth is not None and level > max_depth:
                continue
            records.append(ClauseRecord(resolved, clause_id, title, level, json.loads(pdf_pages),
                                        json.loads(printed_pages), "", version))
        return version, records

    def get_clause(self, doc_id: str, clause_id: str) -> ClauseRecord:
        """Return one clause with its body and the index version it was read from.

        Args:
            doc_id: Standard designation (or a unique part of it).
            clause_id: Clause number, for example "27.3.21.4.3", or an annex letter such as "B".

        Returns:
            The clause record.

        Raises:
            SpecError: When the clause is not in the standard.
        """
        resolved = self.resolve_doc_id(doc_id)
        with self._connect() as connection:
            version = self._version(connection)
            wanted = clause_id.strip()
            row = connection.execute(
                "SELECT clause_id, title, level, pdf_pages, printed_pages, body FROM clauses "
                "WHERE doc_id = ? AND clause_id = ?",
                (resolved, wanted),
            ).fetchone()
            number = wanted.split("#")[0]
            others = tuple(found for (found,) in connection.execute(
                "SELECT clause_id FROM clauses WHERE doc_id = ? AND (clause_id = ? OR clause_id LIKE ?) "
                "AND clause_id != ? ORDER BY seq",
                (resolved, number, f"{number}#%", wanted),
            ))
        if row is None:
            raise SpecError(f"Clause {clause_id} is not in {resolved}. Use toc or search to find the clause number.",
                            f"The clause given is not in {resolved}. Use toc or search to find the clause number.")
        return ClauseRecord(resolved, row[0], row[1], row[2], json.loads(row[3]), json.loads(row[4]), row[5], version,
                            others)

    def get_table(self, doc_id: str, table_id: str) -> TableRecord:
        """Return one table with all its rows.

        Args:
            doc_id: Standard designation (or a unique part of it).
            table_id: Table number, for example "27-56" (a leading "Table " is accepted).

        Returns:
            The table record.

        Raises:
            SpecError: When the table is not in the standard.
        """
        resolved = self.resolve_doc_id(doc_id)
        wanted = re.sub(r"^table\s+", "", table_id.strip(), flags=re.IGNORECASE)
        with self._connect() as connection:
            row = connection.execute(
                "SELECT table_id, title, clause_id, pdf_pages, printed_pages, rows, notes FROM spec_tables "
                "WHERE doc_id = ? AND table_id = ?",
                (resolved, wanted),
            ).fetchone()
            number = wanted.split("#")[0]
            others = [found for (found,) in connection.execute(
                "SELECT table_id FROM spec_tables WHERE doc_id = ? AND (table_id = ? OR table_id LIKE ?) "
                "AND table_id != ? ORDER BY seq",
                (resolved, number, f"{number}#%", wanted),
            )]
        if row is None:
            raise SpecError(f"Table {wanted} is not in {resolved}. Use search to find the table number.",
                            f"The table given is not in {resolved}. Use search to find the table number.")
        return TableRecord(resolved, row[0], row[1], row[2], json.loads(row[3]), json.loads(row[4]),
                           json.loads(row[5]), json.loads(row[6]), others)

    def search(self, query: str, doc_id: str | None = None, limit: int = 10, cursor: str | None = None,
               expand: bool = False) -> SearchPage:
        """Full-text search over clause bodies and tables (BM25, titles weighted higher, stable tie order).

        Args:
            query: Search words; every word must occur. English keywords work best.
            doc_id: Restrict to one standard (or a unique part of its designation).
            limit: Maximum hits per page (1-50).
            cursor: Cursor from the previous page of the same search, or None for the first page.
            expand: Also search known terms (search_terms.json) in the standard's wording (terms.expand_query()).
                A query without a known term is searched as typed either way, with the same cursors.

        Returns:
            One page of hits with the cursor for the next page, and the expansion notes.

        Raises:
            SpecError: For an empty query, an unknown standard, a cursor from another search or index version, or
                (with expand) an unusable term file.
        """
        fts_query, notes = search_query(query, expand)
        resolved = self.resolve_doc_id(doc_id) if doc_id else ""
        page_size = max(1, min(limit, MAX_SEARCH_LIMIT))
        with self._connect() as connection:
            token = _scope_token(self._version(connection), resolved, fts_query)
            offset = _cursor_offset(cursor, token, 1 << 31)
            hits = _hits(connection, fts_query, resolved, page_size + 1, offset)
        next_cursor = f"{token}:{offset + page_size}" if len(hits) > page_size else None
        return SearchPage(hits[:page_size], offset + 1, next_cursor, notes)

    def match(self, fts_query: str, doc_id: str = "", limit: int = 5) -> list[SearchHit]:
        """Return the best hits of an FTS5 query built by this package (no paging), ranked as search() ranks.

        Args:
            fts_query: FTS5 query text whose words are quoted (build_fts_query(), terms.QueryPart.fts).
            doc_id: Full designation to restrict to (from resolve_doc_id()), or "" for all standards.
            limit: Maximum hits (1-50).

        Returns:
            Hits, best first.

        Raises:
            SpecError: When the index cannot be read.
        """
        with self._connect() as connection:
            return _hits(connection, fts_query, doc_id, max(1, min(limit, MAX_SEARCH_LIMIT)), 0)

    @property
    def db_path(self) -> Path:
        """The index file (absolute)."""
        return self._db_path
