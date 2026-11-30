"""Copy a shared index into the local data folder when it changed (run by the Claude Code plugin at session start).

The shared folder holds ieee80211_spec.sqlite as published by make_bundle.ps1 -PublishIndex. The copy is compared by
the source file's path, size and modification time, recorded next to the local index, so an unchanged index is not
copied again. One session at a time updates the local index (the same lock file as an import); a lock is never taken
over, and one older than STALE_LOCK_SECONDS is reported to the user. The new file replaces the local index only after
a complete copy that passes the checks of _index_problem(), and only when the shared file did not change while it was
copied. The record of the source is removed before the index is replaced and
written after it, so any failure on the way makes the next session start copy again.

Messages returned for stdout reach the model's context, so they name no paths; errors (shown to the user) do.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from ieee80211_spec.paths import INDEX_FILE
from ieee80211_spec.store import SCHEMA, SpecError, SpecIndex, create_lock, remove_leftover

STAMP_FILE = "index_source.json"
# A lock older than this was probably left by a killed copy (the plugin hook stops after 300 s); the user is told
# how to clear it. It is not taken over: an import holding the same lock can run longer.
STALE_LOCK_SECONDS = 600
REQUIRED_TABLES = frozenset(re.findall(r"CREATE (?:VIRTUAL )?TABLE (\w+)", SCHEMA))
NOT_SET = ("No IEEE 802.11 index yet. Set the shared index folder of the ieee80211-spec plugin (in Claude Code: "
           "/plugin, Installed, ieee80211-spec, Configure options), then start a new session.")


def sync_index(source_folder: str, data_dir: Path) -> str:
    """Bring the local index up to date with the shared one.

    Args:
        source_folder: Folder holding the shared ieee80211_spec.sqlite; empty (or an unsubstituted
            "${user_config...}" placeholder) when the user has not set it.
        data_dir: Local data folder; the index goes to <data_dir>/index/.

    Returns:
        A one-line message (without paths) when the index was copied, the shared one could not be reached (a readable
        local index is then used), or another session is updating it; "" when nothing changed.

    Raises:
        SpecError: When there is no readable local index and no shared folder is set or reachable, the shared index
            cannot be used by this version of the tool or changed while it was copied, or a file step fails. The
            local index is then unchanged, except when only recording the source failed after the update (the
            message says so); in every case the next session start copies again.
    """
    local = data_dir / INDEX_FILE
    folder = source_folder.strip()
    if not folder or folder.startswith("${"):
        if _readable(local):
            return ""
        raise SpecError(NOT_SET)
    source = Path(folder) / INDEX_FILE.name
    try:
        before = _source_stamp(source)
    except OSError as error:
        if _readable(local):
            return (f"The shared IEEE 802.11 index folder cannot be reached ({error.strerror}); "
                    "the index copied earlier is used.")
        raise SpecError(f"Cannot read {source} ({error.strerror}). Check the shared index folder setting "
                        "and your access to it.") from error
    try:
        local.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise SpecError(f"Cannot create the data folder {local.parent} ({error.strerror}).") from error
    lock_path = local.with_name(f"{local.name}.lock")
    try:
        create_lock(lock_path)
    except FileExistsError:
        _check_lock_age(lock_path)
        return "Another session is updating the IEEE 802.11 index; it is used once that copy finishes."
    try:
        return _copy_when_changed(source, before, local)
    finally:
        remove_leftover(lock_path)


def _copy_when_changed(source: Path, before: dict[str, object], local: Path) -> str:
    """Copy, check and install the shared index unless the recorded source matches (caller holds the lock).

    Args:
        source: Shared index file.
        before: Its stamp read before copying (see _source_stamp()).
        local: Local index file.

    Returns:
        The update message, or "" when the local index already came from this source.

    Raises:
        SpecError: When copying, checking, replacing or recording fails (see sync_index()).
    """
    stamp_path = local.with_name(STAMP_FILE)
    if _read_stamp(stamp_path) == before and _readable(local):
        return ""
    temp = local.with_name(f"{local.name}.sync-{os.getpid()}")
    try:
        try:
            shutil.copyfile(source, temp)
            after = _source_stamp(source)
        except OSError as error:
            raise SpecError(f"Copying {source} failed ({error.strerror}); the local index was not changed.") from error
        if after != before:
            raise SpecError("The shared index was replaced while it was being copied; the local index was not "
                            "changed. It is copied at the next session start.")
        problem = _index_problem(temp, integrity=True)
        if problem:
            raise SpecError(f"The shared index {source} cannot be used ({problem}): it is damaged or was built by "
                            "another version of the tool. The local index was kept; tell the tool maintainer.")
        try:
            stamp_path.unlink(missing_ok=True)
            os.replace(temp, local)
        except OSError as error:
            raise SpecError(f"The local index {local} could not be replaced ({error.strerror}); another session may "
                            "be reading it. It is copied again at the next session start.") from error
        stamp_temp = stamp_path.with_name(f"{stamp_path.name}.{os.getpid()}")
        try:
            stamp_temp.write_text(json.dumps(before), encoding="utf-8")
            os.replace(stamp_temp, stamp_path)
        except OSError as error:
            remove_leftover(stamp_temp)
            raise SpecError(f"The index was updated, but {stamp_path} could not be written ({error.strerror}); "
                            "the index is copied again at the next session start.") from error
    finally:
        remove_leftover(temp)
    return "The IEEE 802.11 index was updated from the shared folder."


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
    """Tell whether a local index exists and can serve queries (the checks of _index_problem() without the slower
    integrity check).

    Args:
        index_path: Local index file.
    """
    return index_path.is_file() and not _index_problem(index_path, integrity=False)


def _index_problem(index_path: Path, integrity: bool) -> str:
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


def _check_lock_age(lock_path: Path) -> None:
    """Report a lock that has been held too long; a lock held for a short time is another session's copy.

    Args:
        lock_path: The index lock another process holds.

    Raises:
        SpecError: When the lock is older than STALE_LOCK_SECONDS (with how to clear it).
    """
    try:
        age = time.time() - lock_path.stat().st_mtime
    except OSError:
        return  # released meanwhile
    if age >= STALE_LOCK_SECONDS:
        raise SpecError(f"The IEEE 802.11 index has been locked for {int(age // 60)} minutes ({lock_path}), so it is "
                        "not updated. If no other Claude Code window is starting and no import is running, delete "
                        "that file; the index is then updated at the next session start.")
