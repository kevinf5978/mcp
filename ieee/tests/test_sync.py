"""Tests of sync_index(): the plugin's copy of a shared index into the local data folder (synthetic index only)."""
from __future__ import annotations

import logging
import os
import shutil
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest

from ieee80211_spec import cli, server as server_module, store, sync
from ieee80211_spec.paths import INDEX_FILE
from ieee80211_spec.store import SCHEMA_VERSION, SpecError, SpecIndex
from ieee80211_spec.sync import STALE_LOCK_SECONDS, STAMP_FILE, sync_index
from tests.test_server import fake_layouts, import_fake

UPDATED = "The IEEE 802.11 index was updated from the shared folder."
KEPT = "The local index was kept"


@pytest.fixture(name="shared")
def fixture_shared(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return a shared folder holding a synthetic ieee80211_spec.sqlite, as make_bundle.ps1 -PublishIndex leaves it."""
    monkeypatch.delenv(cli.DATA_DIR_ENV, raising=False)
    monkeypatch.setattr(cli, "read_pdf", fake_layouts)
    maintainer_data = tmp_path / "maintainer"
    import_fake(tmp_path, maintainer_data)
    shared = tmp_path / "shared"
    shared.mkdir()
    shutil.copyfile(maintainer_data / INDEX_FILE, shared / INDEX_FILE.name)
    return shared


def leftovers(data_dir: Path) -> list[str]:
    """Return the names of partial copies, stamp copies and locks left in the local index folder."""
    folder = (data_dir / INDEX_FILE).parent
    if not folder.is_dir():
        return []
    return sorted(path.name for path in folder.iterdir() if path.name not in {INDEX_FILE.name, STAMP_FILE})


def touch_later(path: Path) -> None:
    """Move a file's modification time one second forward, as a new publication would."""
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))


def synced(shared: Path, local_data: Path) -> tuple[bytes, str]:
    """Run a first sync and return the local index bytes and stamp text."""
    assert sync_index(str(shared), local_data) == UPDATED
    local = local_data / INDEX_FILE
    return local.read_bytes(), local.with_name(STAMP_FILE).read_text(encoding="utf-8")


def test_copies_the_shared_index_once_and_again_after_it_changes(shared: Path, tmp_path: Path) -> None:
    """The first session copies the index; later sessions copy only when the shared file changed."""
    local_data = tmp_path / "local"
    synced(shared, local_data)
    local = local_data / INDEX_FILE
    assert local.read_bytes() == (shared / INDEX_FILE.name).read_bytes()
    assert "IEEE Std 802.11zz-2030" in [spec.doc_id for spec in SpecIndex(local).list_specs()]
    assert sync_index(str(shared), local_data) == ""
    touch_later(shared / INDEX_FILE.name)
    assert sync_index(f"  {shared}  ", local_data) == UPDATED
    assert sync_index(str(shared), local_data) == "" and leftovers(local_data) == []


def test_unset_folder_is_fine_only_with_a_local_index(shared: Path, tmp_path: Path) -> None:
    """Without the setting (empty or an unsubstituted placeholder) a local index is used; with none, say what to set."""
    local_data = tmp_path / "local"
    for unset in ("", "  ", "${user_config.index_folder}"):
        with pytest.raises(SpecError, match="Set the shared index folder of the ieee80211-spec plugin"):
            sync_index(unset, local_data)
    synced(shared, local_data)
    assert sync_index("${user_config.index_folder}", local_data) == ""


def test_unreachable_shared_index(shared: Path, tmp_path: Path) -> None:
    """Without a readable local index the path to check is reported; with one, it is used (no path for the model)."""
    local_data = tmp_path / "local"
    nowhere = str(tmp_path / "nowhere")
    with pytest.raises(SpecError, match=r"Cannot read .*ieee80211_spec\.sqlite .*shared index folder setting"):
        sync_index(nowhere, local_data)
    before, _stamp = synced(shared, local_data)
    message = sync_index(nowhere, local_data)
    assert message.startswith("The shared IEEE 802.11 index folder cannot be reached (")
    assert message.endswith("the index copied earlier is used.") and str(tmp_path) not in message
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
    """A second session starting during a copy leaves the index alone; the first one finishes the update."""
    local_data = tmp_path / "local"
    inner: list[str] = []
    real_copy = shutil.copyfile

    def copy_while_another_session_starts(source: Path, target: Path) -> None:
        """Copy, with another session's sync running in the middle of it."""
        inner.append(sync_index(str(shared), local_data))
        real_copy(source, target)

    monkeypatch.setattr(sync.shutil, "copyfile", copy_while_another_session_starts)
    assert sync_index(str(shared), local_data) == UPDATED
    assert inner == ["Another session is updating the IEEE 802.11 index; it is used once that copy finishes."]
    assert leftovers(local_data) == []


def test_a_lock_is_never_taken_over(shared: Path, tmp_path: Path) -> None:
    """A fresh lock means another session is copying; an old one (a killed copy, or a long import) is reported to the
    user with how to clear it, and stays."""
    local_data = tmp_path / "local"
    lock = local_data / INDEX_FILE.parent / f"{INDEX_FILE.name}.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text("123", encoding="ascii")
    assert sync_index(str(shared), local_data).startswith("Another session is updating")
    assert not (local_data / INDEX_FILE).exists()
    old = lock.stat().st_mtime - STALE_LOCK_SECONDS - 60
    os.utime(lock, (old, old))
    with pytest.raises(SpecError, match=r"locked for 11 minutes .*no import is running, delete that file"):
        sync_index(str(shared), local_data)
    assert lock.read_text(encoding="ascii") == "123" and not (local_data / INDEX_FILE).exists()
    lock.unlink()
    assert sync_index(str(shared), local_data) == UPDATED and leftovers(local_data) == []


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


def replace_failing_for(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make os.replace() in sync fail for targets with this file name."""
    real_replace = os.replace

    def replace(source: str | Path, target: str | Path) -> None:
        """Stand in for os.replace() on a file another process holds open."""
        if Path(target).name == name:
            raise PermissionError(13, "Access is denied")
        real_replace(source, target)

    monkeypatch.setattr(sync.os, "replace", replace)


def test_index_in_use_is_copied_at_the_next_start(shared: Path, tmp_path: Path,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """When the local index cannot be replaced, it stays as it was and the next start copies again."""
    local_data = tmp_path / "local"
    before, _stamp = synced(shared, local_data)
    touch_later(shared / INDEX_FILE.name)
    replace_failing_for(INDEX_FILE.name, monkeypatch)
    with pytest.raises(SpecError, match="could not be replaced .*another session may be reading it"):
        sync_index(str(shared), local_data)
    assert (local_data / INDEX_FILE).read_bytes() == before and leftovers(local_data) == []
    monkeypatch.undo()
    assert sync_index(str(shared), local_data) == UPDATED


def test_stamp_failure_after_the_update_is_retried(shared: Path, tmp_path: Path,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    """If only the source record fails after the index was replaced, say so; the next start copies again."""
    local_data = tmp_path / "local"
    replace_failing_for(STAMP_FILE, monkeypatch)
    with pytest.raises(SpecError, match="The index was updated, but .* could not be written"):
        sync_index(str(shared), local_data)
    assert (local_data / INDEX_FILE).read_bytes() == (shared / INDEX_FILE.name).read_bytes()
    assert not (local_data / INDEX_FILE).with_name(STAMP_FILE).exists() and leftovers(local_data) == []
    monkeypatch.undo()
    assert sync_index(str(shared), local_data) == UPDATED
    assert sync_index(str(shared), local_data) == ""


def test_server_sync_option_reports_and_exits(shared: Path, tmp_path: Path,
                                              capsys: pytest.CaptureFixture[str]) -> None:
    """--sync-index prints the update line on stdout and exits; a failure goes to stderr with exit code 2."""
    local_data = tmp_path / "local"
    assert server_module.main(["--sync-index", str(shared), "--data-dir", str(local_data)]) == 0
    assert capsys.readouterr().out == UPDATED + "\n"
    assert server_module.main(["--sync-index", str(shared), "--data-dir", str(local_data)]) == 0
    assert capsys.readouterr().out == ""
    assert server_module.main(["--sync-index", str(tmp_path / "nowhere"), "--data-dir", str(tmp_path / "new")]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "Cannot read" in captured.err
