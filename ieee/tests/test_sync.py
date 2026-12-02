"""Tests of sync_index() and the server's background copy (--index-from), with a synthetic index only."""
from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters

from ieee80211_spec import cli, server as server_module, store, sync
from ieee80211_spec.paths import INDEX_FILE, SYNC_DIR_NAME
from ieee80211_spec.server import BackgroundSync, create_server
from ieee80211_spec.store import SCHEMA_VERSION, SpecError, SpecIndex
from ieee80211_spec.sync import STAMP_FILE, SyncResult, SyncState, sync_index
from tests.test_server import CURSOR, SRC_DIR, call, fake_layouts, import_fake, ok

UPDATED = SyncResult(SyncState.UPDATED, "The IEEE 802.11 index was updated from the shared folder.")
CURRENT = SyncResult(SyncState.CURRENT, "")
KEPT = "The local index was kept"
LOCK_FILE = f"{INDEX_FILE.name}.sync.lock"
COPY_FILE = f"{INDEX_FILE.name}.sync-copy"
STAMP_TEMP = f"{STAMP_FILE}.tmp"
NOTE = "Index update note for the user (from the start of this session): "
# Run in a child process: sync, but stop for good at one step (argv: shared folder, data folder, step). "copy" waits
# after copying, holding the lock until the test kills the process; a file name ends the process (os._exit, so no
# clean-up runs) just before that file is replaced, "<name>#2" before it is replaced the second time.
STOPPED_SYNC = """
import os, shutil, sys, time
from pathlib import Path
from ieee80211_spec import sync
stop_at = sys.argv[3]
real_copy, real_replace = shutil.copyfile, os.replace
replaced = {}
def copy(source, target):
    real_copy(source, target)
    if stop_at == "copy":
        print("copying", flush=True)
        time.sleep(120)
def replace(source, target):
    name = Path(target).name
    replaced[name] = replaced.get(name, 0) + 1
    if stop_at in (name, f"{name}#{replaced[name]}"):
        os._exit(3)
    real_replace(source, target)
shutil.copyfile, os.replace = copy, replace
sync.sync_index(sys.argv[1], Path(sys.argv[2]))
"""


@pytest.fixture(name="shared")
def fixture_shared(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return a shared folder holding a synthetic ieee80211_spec.sqlite, as make_bundle.ps1 -PublishIndex leaves it."""
    monkeypatch.delenv(cli.DATA_DIR_ENV, raising=False)
    monkeypatch.setattr(cli, "read_pdf", fake_layouts)
    publish(tmp_path, tmp_path / "shared")
    return tmp_path / "shared"


def publish(tmp_path: Path, shared: Path) -> None:
    """Import the fake PDF again (a new index version) and publish the index to a shared folder."""
    maintainer_data = tmp_path / "maintainer"
    import_fake(tmp_path, maintainer_data)
    shared.mkdir(exist_ok=True)
    shutil.copyfile(maintainer_data / INDEX_FILE, shared / INDEX_FILE.name)


def leftovers(data_dir: Path) -> list[str]:
    """Return the names of partial copies and stamp copies left in the local index folder."""
    folder = (data_dir / INDEX_FILE).parent
    if not folder.is_dir():
        return []
    return sorted(path.name for path in folder.iterdir() if path.name not in {INDEX_FILE.name, STAMP_FILE, LOCK_FILE})


def touch_later(path: Path) -> None:
    """Move a file's modification time one second forward, as a new publication would."""
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))


def synced(shared: Path, local_data: Path) -> tuple[bytes, str]:
    """Run a first sync and return the local index bytes and stamp text."""
    assert sync_index(str(shared), local_data) == UPDATED
    local = local_data / INDEX_FILE
    return local.read_bytes(), local.with_name(STAMP_FILE).read_text(encoding="utf-8")


def start_stopped_sync(shared: Path, local_data: Path, stop_at: str) -> subprocess.Popen[str]:
    """Start STOPPED_SYNC in a child process."""
    return subprocess.Popen([sys.executable, "-c", STOPPED_SYNC, str(shared), str(local_data), stop_at],
                            stdout=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": str(SRC_DIR)})


def recorded_stamp(local_data: Path) -> object:
    """Return the stamp recorded next to the local index."""
    return json.loads((local_data / INDEX_FILE).with_name(STAMP_FILE).read_text(encoding="utf-8"))


def other_folder(tmp_path: Path) -> Path:
    """Publish an index to a second shared folder, as another tool's package would name."""
    other = tmp_path / "other"
    publish(tmp_path, other)
    return other


def sync_after_release(shared: Path, local_data: Path, fixed_source: bool = False) -> SyncResult:
    """Sync once the operating system has released the lock of an ended process (it may take a moment)."""
    for _attempt in range(50):
        result = sync_index(str(shared), local_data, fixed_source)
        if result.state is not SyncState.BUSY:
            return result
        time.sleep(0.1)
    return result


def test_copies_the_shared_index_once_and_again_after_it_changes(shared: Path, tmp_path: Path) -> None:
    """The first session copies the index; later sessions copy only when the shared file changed. The lock file
    stays."""
    local_data = tmp_path / "local"
    synced(shared, local_data)
    local = local_data / INDEX_FILE
    assert local.read_bytes() == (shared / INDEX_FILE.name).read_bytes()
    assert "IEEE Std 802.11zz-2030" in [spec.doc_id for spec in SpecIndex(local).list_specs()]
    assert sync_index(str(shared), local_data) == CURRENT
    touch_later(shared / INDEX_FILE.name)
    assert sync_index(f"  {shared}  ", local_data) == UPDATED
    assert sync_index(str(shared), local_data) == CURRENT and leftovers(local_data) == []
    assert local.with_name(LOCK_FILE).is_file()


def test_unset_folder_is_fine_only_with_a_local_index(shared: Path, tmp_path: Path) -> None:
    """Without the setting (empty or an unsubstituted placeholder) a local index is used; with none, say what to set."""
    local_data = tmp_path / "local"
    for unset in ("", "  ", "${user_config.index_folder}"):
        with pytest.raises(SpecError, match="Set the shared index folder of the ieee80211-spec plugin"):
            sync_index(unset, local_data)
    synced(shared, local_data)
    assert sync_index("${user_config.index_folder}", local_data) == SyncResult(
        SyncState.UNCONFIRMED, "No shared IEEE 802.11 index folder is set; the index copied earlier is used.")


def test_unreachable_shared_index(shared: Path, tmp_path: Path) -> None:
    """Without a readable local index the path to check is reported; with one, it is used (no path for the model)."""
    local_data = tmp_path / "local"
    nowhere = str(tmp_path / "nowhere")
    with pytest.raises(SpecError, match=r"Cannot read .*ieee80211_spec\.sqlite .*shared index folder and your access"):
        sync_index(nowhere, local_data)
    before, _stamp = synced(shared, local_data)
    result = sync_index(nowhere, local_data)
    assert result.state is SyncState.UNCONFIRMED
    assert result.message.startswith("The shared IEEE 802.11 index folder cannot be reached (")
    assert result.message.endswith("the index copied earlier is used.") and str(tmp_path) not in result.message
    assert (local_data / INDEX_FILE).read_bytes() == before
    for damage in (lambda path: path.write_bytes(b"not an index"), keep_only_meta):
        damage(local_data / INDEX_FILE)
        with pytest.raises(SpecError, match="Cannot read"):
            sync_index(nowhere, local_data)


def test_unusable_local_index_is_copied_again(shared: Path, tmp_path: Path) -> None:
    """A local index that cannot serve queries is replaced even though the recorded source did not change."""
    local_data = tmp_path / "local"
    synced(shared, local_data)
    keep_only_meta(local_data / INDEX_FILE)
    assert sync_index(str(shared), local_data) == UPDATED
    assert (local_data / INDEX_FILE).read_bytes() == (shared / INDEX_FILE.name).read_bytes()


def keep_only_meta(path: Path) -> None:
    """Replace an index with a SQLite file that has the right schema version and nothing else."""
    path.unlink()
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        connection.execute("INSERT INTO meta VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
        connection.commit()


def remove_specs(path: Path) -> None:
    """Empty the specs table of an index."""
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("DELETE FROM specs")
        connection.commit()


def remove_index_version(path: Path) -> None:
    """Delete the index version that cursors depend on."""
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("DELETE FROM meta WHERE key = 'index_version'")
        connection.commit()


def remove_clauses(path: Path) -> None:
    """Delete every clause row while the specs table still counts them."""
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("DELETE FROM clauses")
        connection.commit()


def damage_pages(path: Path) -> None:
    """Overwrite every page after the first two with 0xFF bytes."""
    data = bytearray(path.read_bytes())
    page_size = int.from_bytes(data[16:18], "big")
    data[2 * page_size:] = b"\xff" * (len(data) - 2 * page_size)
    path.write_bytes(bytes(data))


@pytest.mark.parametrize(("damage", "problem"), [
    (lambda path: path.write_bytes(b"not an index"), "cannot be opened"),
    (lambda path: path.write_bytes(b""), "cannot be opened"),
    (keep_only_meta, "missing tables clauses, search_fts, spec_tables, specs"),
    (remove_specs, "no standard in it"),
    (remove_index_version, "no index version"),
    (remove_clauses, "clauses or tables of IEEE Std 802.11zz-2030 missing"),
    (damage_pages, ""),
])
def test_unusable_shared_index_keeps_the_local_one(shared: Path, tmp_path: Path, damage: Callable[[Path], object],
                                                   problem: str) -> None:
    """A damaged, incomplete, empty or foreign shared file does not replace a working local index."""
    local_data = tmp_path / "local"
    before, stamp_before = synced(shared, local_data)
    damage(shared / INDEX_FILE.name)
    touch_later(shared / INDEX_FILE.name)
    with pytest.raises(SpecError, match=f"cannot be used \\({problem}.*{KEPT}"):
        sync_index(str(shared), local_data)
    assert (local_data / INDEX_FILE).read_bytes() == before
    assert (local_data / INDEX_FILE).with_name(STAMP_FILE).read_text(encoding="utf-8") == stamp_before
    assert leftovers(local_data) == []


def test_one_session_at_a_time_updates_the_index(shared: Path, tmp_path: Path,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    """A second sync starting during a copy (even in the same process) leaves the index alone; the first one
    finishes the update."""
    local_data = tmp_path / "local"
    inner: list[SyncResult] = []
    real_copy = shutil.copyfile

    def copy_while_another_session_starts(source: Path, target: Path) -> None:
        """Copy, with another session's sync running in the middle of it."""
        inner.append(sync_index(str(shared), local_data))
        real_copy(source, target)

    monkeypatch.setattr(sync.shutil, "copyfile", copy_while_another_session_starts)
    assert sync_index(str(shared), local_data) == UPDATED
    assert inner == [SyncResult(SyncState.BUSY, "Another session is updating the IEEE 802.11 index; it is used once "
                                                "that copy finishes.")]
    assert leftovers(local_data) == []


def test_a_killed_copy_releases_the_lock_and_is_cleaned_up(shared: Path, tmp_path: Path) -> None:
    """While a copying process lives, others leave the index alone; once it is killed, the next sync takes the lock,
    removes the partial copy and copies again."""
    local_data = tmp_path / "local"
    before, stamp_before = synced(shared, local_data)
    touch_later(shared / INDEX_FILE.name)
    process = start_stopped_sync(shared, local_data, "copy")
    try:
        assert process.stdout is not None and process.stdout.readline() == "copying\n"
        assert sync_index(str(shared), local_data).state is SyncState.BUSY
    finally:
        process.kill()
        process.wait()
        if process.stdout is not None:
            process.stdout.close()
    local = local_data / INDEX_FILE
    assert local.read_bytes() == before and local.with_name(STAMP_FILE).read_text(encoding="utf-8") == stamp_before
    assert leftovers(local_data) == [COPY_FILE]
    assert sync_after_release(shared, local_data) == UPDATED and leftovers(local_data) == []


@pytest.mark.parametrize(("stop_at", "index_replaced", "full_stamp_kept", "left"), [
    (STAMP_FILE, False, True, [COPY_FILE, STAMP_TEMP]),  # before the stamp is cut down to the source
    (INDEX_FILE.name, False, False, [COPY_FILE]),
    (f"{STAMP_FILE}#2", True, False, [STAMP_TEMP]),  # before the full stamp is written
])
def test_an_update_ended_between_its_steps_is_redone(shared: Path, tmp_path: Path, stop_at: str,
                                                     index_replaced: bool, full_stamp_kept: bool,
                                                     left: list[str]) -> None:
    """A process ended between the steps of an update leaves a stamp that does not match the shared file but still
    names its folder, so the next sync copies again and removes what was left, while a package with another shared
    folder built in still does not replace the index."""
    local_data = tmp_path / "local"
    before, stamp_before = synced(shared, local_data)
    touch_later(shared / INDEX_FILE.name)
    process = start_stopped_sync(shared, local_data, stop_at)
    try:
        assert process.wait(timeout=60) == 3
    finally:
        if process.stdout is not None:
            process.stdout.close()
    local = local_data / INDEX_FILE
    assert local.read_bytes() == ((shared / INDEX_FILE.name).read_bytes() if index_replaced else before)
    assert recorded_stamp(local_data) == (json.loads(stamp_before) if full_stamp_kept
                                          else {"source": str(shared / INDEX_FILE.name)})
    assert leftovers(local_data) == left
    with pytest.raises(SpecError, match="was copied from .*shared.*, not from .*other"):
        sync_after_release(other_folder(tmp_path), local_data, fixed_source=True)
    assert sync_after_release(shared, local_data) == UPDATED and leftovers(local_data) == []
    assert sync_index(str(shared), local_data) == CURRENT


def test_lock_problems_other_than_a_holder_are_errors(shared: Path, tmp_path: Path,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a lock held by another holder means "another session"; other lock failures are reported."""
    local_data = tmp_path / "local"

    def refuse_lock(_descriptor: int, _mode: int, _length: int) -> None:
        """Stand in for msvcrt.locking() failing for another reason than a holder."""
        raise OSError(errno.EINVAL, "Invalid argument")

    monkeypatch.setattr(sync.msvcrt, "locking", refuse_lock)
    with pytest.raises(SpecError, match=r"Cannot lock .*\.sync\.lock \(Invalid argument\)"):
        sync_index(str(shared), local_data)
    monkeypatch.undo()

    def refuse_open(_path: object, _flags: int) -> int:
        """Stand in for os.open() without permission."""
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(sync.os, "open", refuse_open)
    with pytest.raises(SpecError, match=r"Cannot open the index sync lock .*\(Access is denied\)"):
        sync_index(str(shared), local_data)
    monkeypatch.undo()
    monkeypatch.setattr(sync.sys, "platform", "linux")
    with pytest.raises(SpecError, match="supported on Windows only"):
        sync_index(str(shared), local_data)


def test_a_fixed_source_does_not_replace_another_folders_index(shared: Path, tmp_path: Path) -> None:
    """With the shared folder built in, an index copied from another shared folder is reported, not replaced; the
    hook (folder set by the user) switches. Deleting the index folder is the way to switch."""
    local_data = tmp_path / "local"
    other = other_folder(tmp_path)
    assert sync_index(str(shared), local_data, fixed_source=True) == UPDATED
    before = (local_data / INDEX_FILE).read_bytes()
    with pytest.raises(SpecError, match=r"was copied from .*shared.*, not from .*other.*another AI tool .*delete the "
                                        r"folder .*index, and start again"):
        sync_index(str(other), local_data, fixed_source=True)
    assert (local_data / INDEX_FILE).read_bytes() == before
    # The same file named in other letter case is no conflict (it is copied again: the stamp holds the name as given).
    assert sync_index(str(shared).upper(), local_data, fixed_source=True) == UPDATED
    assert sync_index(str(other), local_data) == UPDATED
    shutil.rmtree((local_data / INDEX_FILE).parent)
    assert sync_index(str(shared), local_data, fixed_source=True) == UPDATED


def test_a_fixed_source_does_not_replace_an_index_of_unknown_origin(shared: Path, tmp_path: Path) -> None:
    """A usable local index without a record of its shared folder is not replaced by a package with a folder built
    in; an unusable one is, and the hook (folder set by the user) copies either way."""
    local_data = tmp_path / "local"
    synced(shared, local_data)
    stamp = (local_data / INDEX_FILE).with_name(STAMP_FILE)
    stamp.unlink()
    with pytest.raises(SpecError, match=r"has no record of the shared folder .*delete the folder .*index, and start "
                                        r"again"):
        sync_index(str(shared), local_data, fixed_source=True)
    stamp.write_text("not a stamp", encoding="utf-8")
    with pytest.raises(SpecError, match="has no record of the shared folder"):
        sync_index(str(shared), local_data, fixed_source=True)
    remove_clauses(local_data / INDEX_FILE)
    assert sync_index(str(shared), local_data, fixed_source=True) == UPDATED
    stamp.unlink()
    assert sync_index(str(shared), local_data) == UPDATED


def test_shared_index_replaced_during_the_copy(shared: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A copy whose source changed meanwhile is not installed; the next start copies the new one."""
    local_data = tmp_path / "local"
    before, stamp_before = synced(shared, local_data)
    touch_later(shared / INDEX_FILE.name)
    real_copy = shutil.copyfile

    def copy_then_publish(source: Path, target: Path) -> None:
        """Copy, then let the maintainer publish a new index."""
        real_copy(source, target)
        touch_later(Path(source))

    monkeypatch.setattr(sync.shutil, "copyfile", copy_then_publish)
    with pytest.raises(SpecError, match="replaced while it was being copied; the local index was not changed"):
        sync_index(str(shared), local_data)
    assert (local_data / INDEX_FILE).read_bytes() == before
    assert (local_data / INDEX_FILE).with_name(STAMP_FILE).read_text(encoding="utf-8") == stamp_before
    assert leftovers(local_data) == []
    monkeypatch.undo()
    assert sync_index(str(shared), local_data) == UPDATED


def test_data_folder_that_cannot_be_created(shared: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A data folder that cannot be created is a SpecError naming it, not a traceback."""
    def refuse(_self: Path, *_args: object, **_kwargs: object) -> None:
        """Stand in for Path.mkdir() without permission."""
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(Path, "mkdir", refuse)
    with pytest.raises(SpecError, match=r"Cannot create the data folder .*\(Access is denied\)"):
        sync_index(str(shared), tmp_path / "local")


def test_cleanup_failure_does_not_hide_the_error(shared: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                 caplog: pytest.LogCaptureFixture) -> None:
    """When a partial copy cannot be deleted, the real error is still raised and the leftover is named in a warning."""
    local_data = tmp_path / "local"
    (shared / INDEX_FILE.name).write_bytes(b"not an index")
    real_unlink = Path.unlink

    def refuse_temp(path: Path, missing_ok: bool = False) -> None:
        """Stand in for Path.unlink() on a partial copy held by a virus scanner."""
        if ".sync-" in path.name:
            raise PermissionError(13, "Access is denied")
        real_unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", refuse_temp)
    with caplog.at_level(logging.WARNING, logger=store.__name__):
        with pytest.raises(SpecError, match="cannot be used"):
            sync_index(str(shared), local_data)
    assert "Could not delete" in caplog.text and ".sync-" in caplog.text


def replace_failing_for(name: str, monkeypatch: pytest.MonkeyPatch, skip: int = 0) -> None:
    """Make os.replace() in sync fail for targets with this file name, after letting the first `skip` through."""
    real_replace = os.replace
    passed: list[str | Path] = []

    def replace(source: str | Path, target: str | Path) -> None:
        """Stand in for os.replace() on a file another process holds open."""
        if Path(target).name == name:
            if len(passed) >= skip:
                raise PermissionError(13, "Access is denied")
            passed.append(target)
        real_replace(source, target)

    monkeypatch.setattr(sync.os, "replace", replace)


def test_index_in_use_is_copied_at_the_next_start(shared: Path, tmp_path: Path,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """When the local index cannot be replaced, it stays as it was and the next start copies again; its source is
    still known."""
    local_data = tmp_path / "local"
    other = other_folder(tmp_path)  # before monkeypatch.undo(), which also restores the fixture's fake PDF reader
    before, _stamp = synced(shared, local_data)
    touch_later(shared / INDEX_FILE.name)
    replace_failing_for(INDEX_FILE.name, monkeypatch)
    with pytest.raises(SpecError, match="could not be replaced .*another session may be reading it"):
        sync_index(str(shared), local_data)
    assert (local_data / INDEX_FILE).read_bytes() == before and leftovers(local_data) == []
    monkeypatch.undo()
    with pytest.raises(SpecError, match="was copied from .*shared.*, not from .*other"):
        sync_index(str(other), local_data, fixed_source=True)
    assert sync_index(str(shared), local_data) == UPDATED


def test_stamp_failures_around_the_update(shared: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A stamp that cannot be cut down to the source stops the update before the index is touched; one that cannot
    be completed after it is reported as STAMP_FAILED. Either way the next start copies again, and the source of the
    local index stays known."""
    local_data = tmp_path / "local"
    other = other_folder(tmp_path)  # before monkeypatch.undo(), which also restores the fixture's fake PDF reader
    replace_failing_for(STAMP_FILE, monkeypatch)
    with pytest.raises(SpecError, match=r"index_source\.json could not be written .*the local index was not changed"):
        sync_index(str(shared), local_data)
    assert not (local_data / INDEX_FILE).exists() and leftovers(local_data) == []
    monkeypatch.undo()
    replace_failing_for(STAMP_FILE, monkeypatch, skip=1)
    result = sync_index(str(shared), local_data)
    assert result.state is SyncState.STAMP_FAILED
    assert result.message.startswith("The IEEE 802.11 index was updated, but ")
    assert "could not be written" in result.message
    assert (local_data / INDEX_FILE).read_bytes() == (shared / INDEX_FILE.name).read_bytes()
    assert recorded_stamp(local_data) == {"source": str(shared / INDEX_FILE.name)} and leftovers(local_data) == []
    monkeypatch.undo()
    with pytest.raises(SpecError, match="was copied from .*shared.*, not from .*other"):
        sync_index(str(other), local_data, fixed_source=True)
    assert sync_index(str(shared), local_data) == UPDATED
    assert sync_index(str(shared), local_data) == CURRENT


def test_server_sync_option_reports_and_exits(shared: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                              capsys: pytest.CaptureFixture[str]) -> None:
    """--sync-index prints the update line on stdout and exits; a failure, or an update whose record could not be
    written, goes to stderr with exit code 2 (shown to the user by Claude Code)."""
    local_data = tmp_path / "local"
    arguments = ["--sync-index", str(shared), "--data-dir", str(local_data)]
    assert server_module.main(arguments) == 0
    assert capsys.readouterr().out == UPDATED.message + "\n"
    assert server_module.main(arguments) == 0
    assert capsys.readouterr().out == ""
    assert server_module.main(["--sync-index", str(tmp_path / "nowhere"), "--data-dir", str(tmp_path / "new")]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "Cannot read" in captured.err
    touch_later(shared / INDEX_FILE.name)
    replace_failing_for(STAMP_FILE, monkeypatch, skip=1)
    assert server_module.main(arguments) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err.startswith("ieee80211-spec: The IEEE 802.11 index was updated, but ")


def test_background_copy_explains_a_missing_index(shared: Path, tmp_path: Path) -> None:
    """Before the copy ends the tools say the index is coming and not to answer from memory; after it they answer,
    without a note when the copy confirmed the index."""
    local_data = tmp_path / "local"
    index_sync = BackgroundSync(str(shared), local_data)
    mcp_server = create_server(str(local_data), index_sync)
    text, is_error = call(mcp_server, "list_specs")
    assert is_error and "is being copied from the shared folder" in text and "from memory" in text
    index_sync.run()
    assert "IEEE Std 802.11zz-2030" in ok(mcp_server, "list_specs") and NOTE not in ok(mcp_server, "list_specs")
    index_sync.run()  # a later session: nothing to copy
    assert NOTE not in ok(mcp_server, "get_clause", {"spec": "11zz", "clause": "9.1"})


def test_background_copy_failures_reach_the_tools(shared: Path, tmp_path: Path) -> None:
    """Without a local index a failed copy is the tool error; with one, every answer carries this session's
    problem."""
    local_data = tmp_path / "local"
    failed = BackgroundSync(str(tmp_path / "nowhere"), local_data)
    failed.run()
    text, is_error = call(create_server(str(local_data), failed), "list_specs")
    assert is_error and "list_specs: Cannot read " in text and "from memory" in text
    synced(shared, local_data)
    unreachable = BackgroundSync(str(tmp_path / "nowhere"), local_data)
    unreachable.run()
    mcp_server = create_server(str(local_data), unreachable)
    for name, arguments in (("list_specs", {}), ("get_table", {"spec": "11zz", "table": "9-7"})):
        answer = ok(mcp_server, name, arguments)
        note = answer[answer.index(NOTE):]
        assert note.startswith(f"{NOTE}The shared IEEE 802.11 index folder cannot be reached (")
        assert note.endswith("the index copied earlier is used.")
    other = tmp_path / "other"
    publish(tmp_path, other)
    conflict = BackgroundSync(str(other), local_data)
    conflict.run()
    assert f"{NOTE}The IEEE 802.11 index in " in ok(create_server(str(local_data), conflict), "list_specs")


def test_tools_wait_for_another_sessions_copy(shared: Path, tmp_path: Path) -> None:
    """While another process copies, a session without an index is told to ask later; the index it copies is used
    at once, without a restart or a note."""
    local_data = tmp_path / "local"
    process = start_stopped_sync(shared, local_data, "copy")
    try:
        assert process.stdout is not None and process.stdout.readline() == "copying\n"
        index_sync = BackgroundSync(str(shared), local_data)
        index_sync.run()
        mcp_server = create_server(str(local_data), index_sync)
        text, is_error = call(mcp_server, "list_specs")
        assert is_error and "list_specs: Another session was copying" in text and "from memory" in text
        assert "restart the AI tool" in text
    finally:
        process.kill()
        process.wait()
        if process.stdout is not None:
            process.stdout.close()
    assert sync_after_release(shared, local_data) == UPDATED
    answer = ok(mcp_server, "list_specs")
    assert "IEEE Std 802.11zz-2030" in answer and NOTE not in answer


def test_tools_refuse_an_unusable_local_index(shared: Path, tmp_path: Path) -> None:
    """With a background copy, a local index that fails the copy's checks gives a tool error, never an answer: when
    the shared folder cannot be reached, while another session copies, and when it breaks after a good copy."""
    local_data = tmp_path / "local"
    synced(shared, local_data)
    remove_clauses(local_data / INDEX_FILE)
    unreachable = BackgroundSync(str(tmp_path / "nowhere"), local_data)
    unreachable.run()
    text, is_error = call(create_server(str(local_data), unreachable), "list_specs")
    assert is_error and "list_specs: Cannot read " in text and "from memory" in text
    process = start_stopped_sync(shared, local_data, "copy")
    try:
        assert process.stdout is not None and process.stdout.readline() == "copying\n"
        busy = BackgroundSync(str(shared), local_data)
        busy.run()
        text, is_error = call(create_server(str(local_data), busy), "list_specs")
        assert is_error and "list_specs: Another session was copying" in text
    finally:
        process.kill()
        process.wait()
        if process.stdout is not None:
            process.stdout.close()
    current = BackgroundSync(str(shared), local_data)
    assert sync_after_release(shared, local_data) == UPDATED
    current.run()
    remove_clauses(local_data / INDEX_FILE)
    text, is_error = call(create_server(str(local_data), current), "get_clause", {"spec": "11zz", "clause": "9.1"})
    assert is_error and "The local IEEE 802.11 index " in text and "cannot be used (" in text


def test_cursors_are_refused_after_a_background_update(shared: Path, tmp_path: Path) -> None:
    """A cursor from the index a session started with is refused once a newly published index was copied in."""
    local_data = tmp_path / "local"
    synced(shared, local_data)
    mcp_server = create_server(str(local_data), None)
    first = ok(mcp_server, "get_clause", {"spec": "11zz", "clause": "9.2", "max_chars": 200})
    cursor = CURSOR.search(first)
    assert cursor is not None
    publish(tmp_path, shared)
    assert sync_index(str(shared), local_data, fixed_source=True) == UPDATED
    text, is_error = call(mcp_server, "get_clause", {"spec": "11zz", "clause": "9.2", "cursor": cursor.group(1)})
    assert is_error and "cursor" in text.lower()


def test_index_from_serves_from_its_own_folder(shared: Path, tmp_path: Path) -> None:
    """The server started with --index-from copies into %LOCALAPPDATA%\\ieee80211-spec-sync (not the import folder of
    the environment variable) while it answers on stdio."""
    app_data = tmp_path / "appdata"
    import_folder = tmp_path / "imports"
    parameters = StdioServerParameters(
        command=sys.executable, args=["-X", "utf8", "-m", "ieee80211_spec.server", "--index-from", str(shared)],
        env={"PYTHONPATH": str(SRC_DIR), "LOCALAPPDATA": str(app_data), cli.DATA_DIR_ENV: str(import_folder)},
    )

    async def run() -> str:
        async with Client(parameters) as client:
            for _attempt in range(100):
                result = await client.call_tool("list_specs", {})
                text = getattr(result.content[0], "text", "")
                if not result.is_error:
                    return text
                await asyncio.sleep(0.1)
        return text

    assert "IEEE Std 802.11zz-2030" in asyncio.run(run())
    assert (app_data / SYNC_DIR_NAME / INDEX_FILE).is_file() and not import_folder.exists()


def test_index_from_needs_a_data_folder(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Without --data-dir and LOCALAPPDATA the server says what to pass instead of serving."""
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    assert server_module.main(["--index-from", "anywhere"]) == 2
    assert "pass --data-dir" in capsys.readouterr().err
