"""Copy a shared index into a local data folder when it changed.

Run by the Claude Code plugin's session-start hook (server --sync-index) and, in a background thread, by a server
started with --index-from (the Codex, Cursor and Antigravity packages).

The shared folder holds ieee80211_spec.sqlite as published by make_bundle.ps1 -PublishIndex. The copy is compared by
the source file's path, size and modification time, recorded next to the local index, so an unchanged index is not
copied again. One process at a time updates the local index: it holds an operating-system lock on the first byte of
"<index>.sync.lock" (the file stays), which the system releases when the process ends, even when it is killed. The new
file replaces the local index only after a complete copy that passes the checks of index_problem(), and only when the
shared file did not change while it was copied. Before the index is replaced, the record keeps only the source's path,
and the full record is written after it: any failure on the way makes the next start copy again, while the source of
the local index stays known (a package with the shared folder built in replaces only an index from that folder). A sync
folder is not an import target: imports take another lock ("<index>.lock").

Messages of UPDATED, CURRENT, UNCONFIRMED and BUSY results name no paths (the hook prints them into the model's
context); errors and STAMP_FAILED messages, which ask the user to act, do.
"""
from __future__ import annotations

import enum
import errno
import json
import os
import re
import shutil
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

from ieee80211_spec.paths import INDEX_FILE
from ieee80211_spec.store import SCHEMA, SpecError, SpecIndex, remove_leftover

if sys.platform == "win32":
    import msvcrt

STAMP_FILE = "index_source.json"
REQUIRED_TABLES = frozenset(re.findall(r"CREATE (?:VIRTUAL )?TABLE (\w+)", SCHEMA))
NOT_SET = ("No IEEE 802.11 index yet. Set the shared index folder of the ieee80211-spec plugin (in Claude Code: "
           "/plugin, Installed, ieee80211-spec, Configure options), then start a new session.")


class SyncState(enum.Enum):
    """What sync_index() did; a failure raises SpecError instead."""

    UPDATED = "updated"  # copied from the shared folder
    CURRENT = "current"  # the local index already came from the shared file as it is now
    UNCONFIRMED = "unconfirmed"  # no shared folder set or reachable: the local index is used without checking it
    BUSY = "busy"  # another process is updating the local index
    STAMP_FAILED = "stamp_failed"  # the index was updated, but the record of its source could not be written


@dataclass(frozen=True)
class SyncResult:
    """Outcome of sync_index().

    Attributes:
        state: What happened.
        message: One line for the user or the model ("" for CURRENT).
    """

    state: SyncState
    message: str


def sync_index(source_folder: str, data_dir: Path, fixed_source: bool = False) -> SyncResult:
    """Bring the local index up to date with the shared one.

    Args:
        source_folder: Folder holding the shared ieee80211_spec.sqlite; empty (or an unsubstituted
            "${user_config...}" placeholder) when the user has not set it.
        data_dir: Local data folder; the index goes to <data_dir>/index/.
        fixed_source: The shared folder is built into the package (--index-from), so a local index recorded as
            copied from another folder, or a usable one without a record of its folder, may belong to another tool on
            this computer and is not replaced.

    Returns:
        What was done. A readable local index is used when no shared folder is set or reachable (UNCONFIRMED);
        nothing is waited for when another process holds the lock (BUSY).

    Raises:
        SpecError: When there is no readable local index and no shared folder is set or reachable, the local index
            came from another shared folder (fixed_source), the shared index cannot be used by this version of the
            tool or changed while it was copied, the lock cannot be taken for another reason than a holder, or a
            file step fails. The local index is then unchanged and the next start tries again.
    """
    local = data_dir / INDEX_FILE
    folder = source_folder.strip()
    if not folder or folder.startswith("${"):
        if _readable(local):
            return SyncResult(SyncState.UNCONFIRMED,
                              "No shared IEEE 802.11 index folder is set; the index copied earlier is used.")
        raise SpecError(NOT_SET)
    source = Path(folder) / INDEX_FILE.name
    try:
        before = _source_stamp(source)
    except OSError as error:
        if _readable(local):
            return SyncResult(SyncState.UNCONFIRMED, f"The shared IEEE 802.11 index folder cannot be reached "
                                                     f"({error.strerror}); the index copied earlier is used.")
        raise SpecError(f"Cannot read {source} ({error.strerror}). Check the shared index folder and your access "
                        "to it (network, VPN).") from error
    try:
        local.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise SpecError(f"Cannot create the data folder {local.parent} ({error.strerror}).") from error
    with _sync_lock(local.with_name(f"{local.name}.sync.lock")) as locked:
        if not locked:
            return SyncResult(SyncState.BUSY, "Another session is updating the IEEE 802.11 index; it is used once "
                                              "that copy finishes.")
        return _copy_when_changed(source, before, local, fixed_source)


@contextmanager
def _sync_lock(lock_path: Path) -> Iterator[bool]:
    """Hold the operating-system lock on the first byte of the sync lock file, without waiting for it.

    Every call opens its own descriptor, so a second sync in the same process is refused like another process.

    Args:
        lock_path: The sync lock file (created when missing, never deleted).

    Yields:
        True while this call holds the lock; False when another holder has it.

    Raises:
        SpecError: When the lock file cannot be opened or locked for another reason, or not on Windows.
    """
    # msvcrt is imported on Windows, the only platform that passes this check.
    # pylint: disable=possibly-used-before-assignment
    if sys.platform != "win32":
        raise SpecError("Copying a shared index is supported on Windows only.")
    try:
        descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT)
    except OSError as error:
        raise SpecError(f"Cannot open the index sync lock {lock_path} ({error.strerror}). Check that the data folder "
                        "is writable.") from error
    try:
        os.lseek(descriptor, 0, os.SEEK_SET)  # msvcrt.locking() locks from the current position
        try:
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
            locked = True
        except OSError as error:
            if error.errno != errno.EACCES:
                raise SpecError(f"Cannot lock {lock_path} ({error.strerror}).") from error
            locked = False
        try:
            yield locked
        finally:
            if locked:
                os.lseek(descriptor, 0, os.SEEK_SET)
                with suppress(OSError):  # closing the descriptor below releases the lock as well
                    msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
    finally:
        os.close(descriptor)


def _copy_when_changed(source: Path, before: dict[str, object], local: Path, fixed_source: bool) -> SyncResult:
    """Copy, check and install the shared index unless the recorded source matches (caller holds the lock).

    Args:
        source: Shared index file.
        before: Its stamp read before copying (see _source_stamp()).
        local: Local index file.
        fixed_source: Refuse to replace an index recorded as copied from another shared file, or a usable index
            without a record of its source.

    Returns:
        UPDATED, CURRENT, or STAMP_FAILED when only recording the source failed after the update.

    Raises:
        SpecError: When the source conflicts, or copying, checking or replacing fails (see sync_index()).
    """
    stamp_path = local.with_name(STAMP_FILE)
    temp = local.with_name(f"{local.name}.sync-copy")
    for leftover in (temp, stamp_path.with_name(f"{STAMP_FILE}.tmp")):  # left by a process ended during an update
        remove_leftover(leftover)
    recorded = _read_stamp(stamp_path)
    if recorded == before and _readable(local):
        return SyncResult(SyncState.CURRENT, "")
    recorded_source = recorded.get("source") if isinstance(recorded, dict) else None
    switch = (f"To switch this computer to {source.parent}, close every AI tool that uses the index, delete the folder "
              f"{local.parent}, and start again.")
    if fixed_source and isinstance(recorded_source, str):
        if os.path.normcase(recorded_source) != os.path.normcase(str(source)):
            raise SpecError(f"The IEEE 802.11 index in {local.parent} was copied from {recorded_source}, not from "
                            f"{source}, so it is not replaced: another AI tool on this computer uses that shared "
                            f"folder. {switch}")
    elif fixed_source and _readable(local):
        raise SpecError(f"The IEEE 802.11 index in {local.parent} has no record of the shared folder it was copied "
                        f"from, so it is not replaced by {source}: another AI tool on this computer may use another "
                        f"shared folder. {switch}")
    try:
        try:
            shutil.copyfile(source, temp)
            after = _source_stamp(source)
        except OSError as error:
            raise SpecError(f"Copying {source} failed ({error.strerror}); the local index was not changed.") from error
        if after != before:
            raise SpecError("The shared index was replaced while it was being copied; the local index was not "
                            "changed. It is copied at the next start.")
        problem = index_problem(temp, integrity=True)
        if problem:
            raise SpecError(f"The shared index {source} cannot be used ({problem}): it is damaged or was built by "
                            "another version of the tool. The local index was kept; tell the tool maintainer.")
        try:
            _write_stamp(stamp_path, {"source": before["source"]})  # until the full record: copy again next time
        except OSError as error:
            raise SpecError(f"{stamp_path} could not be written ({error.strerror}); the local index was not changed. "
                            "It is copied again at the next start.") from error
        try:
            os.replace(temp, local)
        except OSError as error:
            raise SpecError(f"The local index {local} could not be replaced ({error.strerror}); another session may "
                            "be reading it. It is copied again at the next start.") from error
        try:
            _write_stamp(stamp_path, before)
        except OSError as error:
            return SyncResult(SyncState.STAMP_FAILED, f"The IEEE 802.11 index was updated, but {stamp_path} could not "
                                                      f"be written ({error.strerror}); the index is copied again at "
                                                      "the next start.")
    finally:
        remove_leftover(temp)
    return SyncResult(SyncState.UPDATED, "The IEEE 802.11 index was updated from the shared folder.")


def _source_stamp(source: Path) -> dict[str, object]:
    """Describe the shared index file by path, size and modification time.

    Args:
        source: Shared index file.

    Returns:
        The stamp recorded next to the local index.

    Raises:
        OSError: When the file cannot be reached.
    """
    stat = source.stat()
    return {"source": str(source), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}


def _write_stamp(stamp_path: Path, stamp: dict[str, object]) -> None:
    """Replace the stamp file through a temporary file, so that it is never left half written.

    Args:
        stamp_path: The stamp file next to the local index.
        stamp: What to record (see _source_stamp()).

    Raises:
        OSError: When it cannot be written; the temporary file is removed.
    """
    stamp_temp = stamp_path.with_name(f"{STAMP_FILE}.tmp")
    try:
        stamp_temp.write_text(json.dumps(stamp), encoding="utf-8")
        os.replace(stamp_temp, stamp_path)
    except OSError:
        remove_leftover(stamp_temp)
        raise


def _read_stamp(stamp_path: Path) -> object:
    """Return the recorded stamp, or None when it is missing or unreadable (the index is then copied).

    Args:
        stamp_path: The stamp file next to the local index.
    """
    try:
        return json.loads(stamp_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _readable(index_path: Path) -> bool:
    """Tell whether a local index exists and can serve queries (the checks of index_problem() without the slower
    integrity check).

    Args:
        index_path: Local index file.
    """
    return index_path.is_file() and not index_problem(index_path, integrity=False)


def index_problem(index_path: Path, integrity: bool) -> str:
    """Check that an index can serve queries: schema version, tables, index version and complete standards.

    Args:
        index_path: Index file to check.
        integrity: Also run SQLite's PRAGMA quick_check (under 1 s for the full index; used on new copies).

    Returns:
        What is wrong, or "" when the index is usable.
    """
    try:
        SpecIndex(index_path)
        with closing(sqlite3.connect(f"{index_path.resolve().as_uri()}?mode=ro", uri=True)) as connection:
            return _structure_problem(connection, integrity) or _content_problem(connection)
    except (SpecError, sqlite3.Error) as error:
        return f"cannot be opened: {type(error).__name__}"


def _structure_problem(connection: sqlite3.Connection, integrity: bool) -> str:
    """Check the tables, the index version (cursors depend on it) and optionally SQLite's page structure.

    Args:
        connection: Open connection to the index.
        integrity: Also run PRAGMA quick_check.

    Returns:
        What is wrong, or "".
    """
    tables = {name for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    missing = sorted(REQUIRED_TABLES - tables)
    if missing:
        return f"missing tables {', '.join(missing)}"
    version = connection.execute("SELECT value FROM meta WHERE key = 'index_version'").fetchone()
    if not version or not version[0]:
        return "no index version"
    if integrity and connection.execute("PRAGMA quick_check").fetchone() != ("ok",):
        return "integrity check failed"
    return ""


def _content_problem(connection: sqlite3.Connection) -> str:
    """Check that the index holds at least one standard and every clause and table its summary counts.

    Args:
        connection: Open connection to an index whose tables exist.

    Returns:
        What is wrong, or "".
    """
    specs = connection.execute("SELECT doc_id, clause_count, table_count FROM specs").fetchall()
    if not specs:
        return "no standard in it"
    clauses = dict(connection.execute("SELECT doc_id, count(*) FROM clauses GROUP BY doc_id").fetchall())
    tables = dict(connection.execute("SELECT doc_id, count(*) FROM spec_tables GROUP BY doc_id").fetchall())
    for doc_id, clause_count, table_count in specs:
        if not clause_count or clauses.get(doc_id, 0) != clause_count or tables.get(doc_id, 0) != table_count:
            return f"clauses or tables of {doc_id} missing"
    return ""
