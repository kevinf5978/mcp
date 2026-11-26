"""Tests for the SQLite index (store.py): atomic import, queries, search and paging."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from ieee80211_spec import store
from ieee80211_spec.document import Clause, SpecDocument, SpecTable
from ieee80211_spec.render import render_clause
from ieee80211_spec.store import (
    ClauseRecord,
    ImportedSpec,
    SpecError,
    SpecIndex,
    build_fts_query,
    import_documents,
    page_text,
)


def make_spec(doc_id: str = "IEEE Std 802.11zz-2030", body: str = "the transmit spectral mask applies") -> ImportedSpec:
    """Build a small synthetic standard.

    Args:
        doc_id: Designation.
        body: Body text of clause 9.2.

    Returns:
        ImportedSpec with three clauses and one table.
    """
    clauses = [
        Clause("9", "Physical layer", [10], ["9"], []),
        Clause("9.2", "Mask rules", [11, 12], ["10", "11"], body.split("\n")),
        Clause("9.2.1", "Details", [12], ["11"], ["more detail"]),
    ]
    table = SpecTable("9-7", "Allowed values", "9.2", [12], ["11"], [("Kind", "Limit"), ("A", "–5")])
    document = SpecDocument(doc_id, 20, clauses, [table], duplicate_headings=0)
    return ImportedSpec(document, "zz.pdf", "ab" * 32)


@pytest.fixture(name="index_path")
def fixture_index_path(tmp_path: Path) -> Path:
    """Return an index path in a fresh temporary data folder."""
    return tmp_path / "index" / "spec.sqlite"


def test_import_and_queries(index_path: Path) -> None:
    """Imported clauses, tables and summaries can be read back."""
    version = import_documents(index_path, [make_spec()])
    index = SpecIndex(index_path)
    assert index.get_clause("11zz", "9").index_version == version
    [info] = index.list_specs()
    assert (info.doc_id, info.clause_count, info.table_count) == ("IEEE Std 802.11zz-2030", 3, 1)
    clause = index.get_clause("11zz", "9.2")
    assert (clause.title, clause.pdf_pages, clause.printed_pages) == ("Mask rules", [11, 12], ["10", "11"])
    table = index.get_table("802.11zz-2030", "Table 9-7")
    assert table.rows == [["Kind", "Limit"], ["A", "–5"]]
    assert [record.clause_id for record in index.toc("11zz", prefix="9.2")] == ["9.2", "9.2.1"]
    assert [record.clause_id for record in index.toc("11zz", max_depth=1)] == ["9"]


def test_reimport_replaces_only_that_standard(index_path: Path) -> None:
    """Re-importing a designation replaces its rows; other standards stay."""
    import_documents(index_path, [make_spec("IEEE Std 802.11zz-2030"), make_spec("IEEE Std 802.11yy-2031")])
    first_version = SpecIndex(index_path).get_clause("11zz", "9.2").index_version
    import_documents(index_path, [make_spec("IEEE Std 802.11zz-2030", body="replaced text")])
    index = SpecIndex(index_path)
    assert index.get_clause("11zz", "9.2").index_version != first_version
    assert index.get_clause("11zz", "9.2").body == "replaced text"
    assert index.get_clause("11yy", "9.2").body == "the transmit spectral mask applies"
    assert [hit.doc_id for hit in index.search("replaced").hits] == ["IEEE Std 802.11zz-2030"]


def test_failed_import_keeps_previous_index(index_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An error during import leaves the old index file untouched and no temporary file behind."""
    import_documents(index_path, [make_spec()])
    before = index_path.read_bytes()

    def fail(*_args: object) -> None:
        """Simulate a failure while writing rows."""
        raise RuntimeError("disk full")

    monkeypatch.setattr(store, "_replace_document", fail)
    with pytest.raises(RuntimeError):
        import_documents(index_path, [make_spec(body="new")])
    assert index_path.read_bytes() == before
    assert list(index_path.parent.iterdir()) == [index_path]


def test_locked_index_file_reports_how_to_fix(index_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When the index cannot be replaced, the error says to close the program using it."""
    import_documents(index_path, [make_spec()])

    def locked(*_args: object) -> None:
        """Simulate Windows refusing to replace an open file."""
        raise PermissionError("in use")

    monkeypatch.setattr(os, "replace", locked)
    with pytest.raises(SpecError, match="in use"):
        import_documents(index_path, [make_spec()])
    assert list(index_path.parent.iterdir()) == [index_path]


def test_schema_mismatch_is_rejected(index_path: Path) -> None:
    """An index from another schema version must be rebuilt."""
    import_documents(index_path, [make_spec()])
    with sqlite3.connect(index_path) as connection:
        connection.execute("UPDATE meta SET value='0' WHERE key='schema_version'")
    with pytest.raises(SpecError, match="Delete it and import"):
        import_documents(index_path, [make_spec()])


def test_missing_index_and_unknown_names(index_path: Path) -> None:
    """Missing index, unknown or ambiguous standard, unknown clause and table give actionable errors."""
    with pytest.raises(SpecError, match="Import a PDF first"):
        SpecIndex(index_path)
    import_documents(index_path, [make_spec("IEEE Std 802.11zz-2030"), make_spec("IEEE Std 802.11zy-2030")])
    index = SpecIndex(index_path)
    with pytest.raises(SpecError, match="matches several"):
        index.resolve_doc_id("2030")
    with pytest.raises(SpecError, match="is not imported"):
        index.resolve_doc_id("11be")
    with pytest.raises(SpecError, match="Clause 9.9"):
        index.get_clause("11zz", "9.9")
    with pytest.raises(SpecError, match="Table 9-99"):
        index.get_table("11zz", "9-99")


def test_search_requires_every_word_and_ranks_titles(index_path: Path) -> None:
    """All words must occur; dotted terms match; FTS operators typed by the user are plain words."""
    import_documents(index_path, [make_spec(body="EVM limits for 802.11zz devices\nspectral mask level")])
    index = SpecIndex(index_path)
    assert [hit.ref for hit in index.search("mask rules").hits] == ["9.2"]
    assert [hit.ref for hit in index.search("802.11zz EVM").hits] == ["9.2"]
    assert not index.search("mask nonexistentword").hits
    assert [hit.ref for hit in index.search("Allowed values").hits] == ["9-7"]
    assert index.search("Allowed values").hits[0].title == "Allowed values"
    assert not index.search("mask OR NEAR").hits
    assert build_fts_query('a "b" c*') == '"a" "b" "c"'
    with pytest.raises(SpecError, match="at least one word"):
        build_fts_query("--")




def make_record(body: str, clause_id: str = "9.2", version: str = "v1") -> ClauseRecord:
    """Build a clause record for paging tests.

    Args:
        body: Clause body.
        clause_id: Clause number.
        version: Index version the record claims to come from.

    Returns:
        The record.
    """
    return ClauseRecord("IEEE Std 802.11zz-2030", clause_id, "Title", 2, [1], ["0"], body, version)


def test_page_text_covers_text_once_and_rejects_foreign_cursors() -> None:
    """Parts cover the body exactly once; cursors from another clause, index version or range are rejected."""
    record = make_record("".join(f"line {number:03d}\n" for number in range(100)))
    parts, cursor = [], None
    while True:
        part, cursor = page_text(record, cursor, 200)
        parts.append(part)
        if cursor is None:
            break
    assert "".join(parts) == record.body
    assert all(part.endswith("\n") for part in parts)
    _, first_cursor = page_text(record, None, 200)
    assert first_cursor is not None
    with pytest.raises(SpecError, match="another request"):
        page_text(make_record(record.body, clause_id="9.3"), first_cursor, 200)
    with pytest.raises(SpecError, match="another request"):
        page_text(make_record(record.body, version="v2"), first_cursor, 200)
    token = first_cursor.partition(":")[0]
    with pytest.raises(SpecError, match="out of range"):
        page_text(record, f"{token}:999999", 200)
    with pytest.raises(SpecError, match="Malformed"):
        page_text(record, f"{token}:abc", 200)


def test_get_clause_reports_the_version_it_was_read_from(index_path: Path) -> None:
    """The clause and the index version come from the same read, so a re-import invalidates old cursors."""
    first_version = import_documents(index_path, [make_spec(body="\n".join(["x" * 150] * 10))])
    record = SpecIndex(index_path).get_clause("11zz", "9.2")
    assert record.index_version == first_version
    _, cursor = page_text(record, None, 200)
    import_documents(index_path, [make_spec(body="\n".join(["y" * 150] * 10))])
    newer = SpecIndex(index_path).get_clause("11zz", "9.2")
    with pytest.raises(SpecError, match="index changed"):
        page_text(newer, cursor, 200)


def test_import_lock_blocks_a_second_import(index_path: Path) -> None:
    """While the lock file exists another import is refused; a normal import removes its lock."""
    import_documents(index_path, [make_spec()])
    assert not index_path.with_name(f"{index_path.name}.lock").exists()
    index_path.with_name(f"{index_path.name}.lock").write_text("123", encoding="ascii")
    with pytest.raises(SpecError, match="Another import is running"):
        import_documents(index_path, [make_spec("IEEE Std 802.11yy-2031")])
    assert [spec.doc_id for spec in SpecIndex(index_path).list_specs()] == ["IEEE Std 802.11zz-2030"]


def test_search_pages_without_gaps_and_rejects_stale_cursor(index_path: Path) -> None:
    """Paging returns each hit once in a stable order; a cursor from before a re-import is rejected."""
    specs = [make_spec(f"IEEE Std 802.11z{letter}-2030") for letter in "abcdefg"]
    import_documents(index_path, specs)
    index = SpecIndex(index_path)
    full = [(hit.doc_id, hit.ref) for hit in index.search("spectral mask", limit=50).hits]
    assert len(full) == 7
    paged, cursor = [], None
    while True:
        page = index.search("spectral mask", limit=3, cursor=cursor)
        paged += [(hit.doc_id, hit.ref) for hit in page.hits]
        cursor = page.next_cursor
        if cursor is None:
            break
    assert paged == full
    first = index.search("spectral mask", limit=3)
    with pytest.raises(SpecError, match="another request"):
        index.search("other words", limit=3, cursor=first.next_cursor)
    import_documents(index_path, [make_spec("IEEE Std 802.11za-2030")])
    with pytest.raises(SpecError, match="index changed"):
        SpecIndex(index_path).search("spectral mask", limit=3, cursor=first.next_cursor)


def test_empty_name_relative_path_and_damaged_index(
    index_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An empty standard name is refused; a relative index path works; a damaged index gives a fix hint."""
    import_documents(index_path, [make_spec()])
    with pytest.raises(SpecError, match="Give the standard name"):
        SpecIndex(index_path).resolve_doc_id("  ")
    monkeypatch.chdir(tmp_path)
    assert SpecIndex(Path("index") / "spec.sqlite").get_clause("11zz", "9.2").title == "Mask rules"
    damaged = tmp_path / "damaged.sqlite"
    damaged.write_bytes(b"this is not a database" * 100)
    with pytest.raises(SpecError, match="Delete it and import"):
        SpecIndex(damaged)


def test_reader_rejects_other_schema_version(index_path: Path) -> None:
    """Queries refuse an index written by another version of the tool."""
    import_documents(index_path, [make_spec()])
    with sqlite3.connect(index_path) as connection:
        connection.execute("UPDATE meta SET value='1' WHERE key='schema_version'")
    with pytest.raises(SpecError, match="another version"):
        SpecIndex(index_path)


def test_lock_create_failure_is_reported(index_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A lock that cannot be created (read-only folder) becomes a SpecError naming the lock file."""
    index_path.parent.mkdir(parents=True)

    def refuse(*_args: object, **_kwargs: object) -> int:
        """Simulate a read-only data folder."""
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(os, "open", refuse)
    with pytest.raises(SpecError, match="Cannot create the import lock"):
        import_documents(index_path, [make_spec()])


def test_lock_write_failure_closes_and_removes_lock(index_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A lock write error becomes SpecError; the descriptor is closed once and the lock file removed."""
    index_path.parent.mkdir(parents=True)
    closed: list[int] = []
    real_close = os.close

    def disk_full(*_args: object) -> int:
        """Simulate a full disk while writing the lock."""
        raise OSError(28, "No space left on device")

    def counting_close(descriptor: int) -> None:
        """Record closed descriptors."""
        closed.append(descriptor)
        real_close(descriptor)

    monkeypatch.setattr(os, "write", disk_full)
    monkeypatch.setattr(os, "close", counting_close)
    with pytest.raises(SpecError, match="Cannot write the import lock"):
        import_documents(index_path, [make_spec()])
    assert len(closed) == 1
    assert not index_path.with_name(f"{index_path.name}.lock").exists()


def test_write_failure_keeps_old_index_and_does_not_blame_it(index_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A database error while writing the new index says the old index is unchanged (not damaged)."""
    import_documents(index_path, [make_spec()])
    before = index_path.read_bytes()

    def disk_full(*_args: object) -> None:
        """Simulate SQLite failing to write."""
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(store, "_replace_document", disk_full)
    with pytest.raises(SpecError, match="existing index was not changed"):
        import_documents(index_path, [make_spec(body="new")])
    assert index_path.read_bytes() == before


def test_io_error_reading_copied_schema_does_not_blame_old_index(
    index_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An I/O error (not corruption) while reading the copied index says the old index is unchanged."""
    import_documents(index_path, [make_spec()])
    before = index_path.read_bytes()

    def io_error(*_args: object) -> None:
        """Simulate SQLITE_IOERR while reading the schema of the temporary copy."""
        error = sqlite3.OperationalError("disk I/O error")
        error.sqlite_errorcode = sqlite3.SQLITE_IOERR
        raise error

    monkeypatch.setattr(store, "_ensure_schema", io_error)
    with pytest.raises(SpecError, match="existing index was not changed"):
        import_documents(index_path, [make_spec(body="new")])
    assert index_path.read_bytes() == before


def test_damaged_existing_index_is_reported_on_import(index_path: Path) -> None:
    """An existing index that is not a database is reported as damaged with the fix."""
    index_path.parent.mkdir(parents=True)
    index_path.write_bytes(b"not a database" * 100)
    with pytest.raises(SpecError, match="is damaged"):
        import_documents(index_path, [make_spec()])


def test_cleanup_failure_does_not_hide_the_original_error(
    index_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """If the temporary file cannot be deleted, the original error still surfaces and a warning names the file."""
    import_documents(index_path, [make_spec()])

    def fail(*_args: object) -> None:
        """Simulate a failure while writing rows."""
        raise RuntimeError("original problem")

    real_unlink = Path.unlink

    def stuck_temp(path: Path, missing_ok: bool = False) -> None:
        """Refuse to delete temporary index files only."""
        if ".tmp-" in path.name:
            raise PermissionError(13, "in use")
        real_unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(store, "_replace_document", fail)
    monkeypatch.setattr(Path, "unlink", stuck_temp)
    with pytest.raises(RuntimeError, match="original problem"):
        import_documents(index_path, [make_spec()])
    assert "delete it by hand" in caplog.text
    assert not index_path.with_name(f"{index_path.name}.lock").exists()


def test_lock_that_cannot_be_removed_after_success_is_reported(
    index_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A successful import whose lock file cannot be removed tells the user to delete it."""
    real_unlink = Path.unlink

    def stuck_lock(path: Path, missing_ok: bool = False) -> None:
        """Refuse to delete the lock file only."""
        if path.name.endswith(".lock"):
            raise PermissionError(13, "in use")
        real_unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", stuck_lock)
    with pytest.raises(SpecError, match="could not be removed"):
        import_documents(index_path, [make_spec()])
    monkeypatch.undo()
    assert SpecIndex(index_path).get_clause("11zz", "9.2").title == "Mask rules"


def test_search_cursor_is_bound_to_the_standard_filter(index_path: Path) -> None:
    """A cursor from a search over all standards is refused for the same words restricted to one standard."""
    import_documents(index_path, [make_spec(f"IEEE Std 802.11z{letter}-2030") for letter in "abc"])
    index = SpecIndex(index_path)
    first = index.search("spectral mask", limit=1)
    with pytest.raises(SpecError, match="another request"):
        index.search("spectral mask", doc_id="11za", limit=1, cursor=first.next_cursor)


def test_table_notes_and_other_occurrences(index_path: Path) -> None:
    """Notes are stored with the table and searchable; each occurrence names the other parts with its number."""
    spec = make_spec()
    tables = [SpecTable("9-7", "Allowed values", "9.2", [12], ["11"], [("Kind", "Limit")], ["NOTE—Zeta level only."]),
              SpecTable("9-8", "Other", "9.2", [12], ["11"], [("Kind",)]),
              SpecTable("9-7#2", "Allowed values", "9.2", [14], ["13"], [("B", "–8")])]
    document = SpecDocument(spec.document.doc_id, 20, spec.document.clauses, tables)
    import_documents(index_path, [ImportedSpec(document, "zz.pdf", "ab" * 32)])
    index = SpecIndex(index_path)
    first = index.get_table("11zz", "9-7")
    assert (first.notes, first.other_occurrences) == (["NOTE—Zeta level only."], ["9-7#2"])
    assert index.get_table("11zz", "9-7#2").other_occurrences == ["9-7"]
    assert not index.get_table("11zz", "9-8").other_occurrences
    assert [hit.ref for hit in index.search("zeta").hits] == ["9-7"]


def test_figure_marker_is_shown_but_not_searched(index_path: Path) -> None:
    """The figure marker line stays in the clause text but its wording does not make the clause a search hit."""
    marker = "[Figure 9-5 on PDF page 12: the drawing is not extracted; quokka]"
    import_documents(index_path, [make_spec(body=f"{marker}\nFigure 9-5—Example mask")])
    index = SpecIndex(index_path)
    assert marker in index.get_clause("11zz", "9.2").body
    assert not index.search("quokka").hits
    assert [hit.ref for hit in index.search("example mask").hits] == ["9.2"]


def test_clauses_numbered_alike_point_to_each_other(index_path: Path) -> None:
    """get_clause names the other clauses with the same number; the rendered text says to read them."""
    spec = make_spec()
    clauses = [*spec.document.clauses, Clause("9.2#2", "Second part", [13], ["12"], ["other text"])]
    document = SpecDocument(spec.document.doc_id, 20, clauses, spec.document.tables)
    import_documents(index_path, [ImportedSpec(document, "zz.pdf", "ab" * 32)])
    index = SpecIndex(index_path)
    assert index.get_clause("11zz", "9.2").other_occurrences == ("9.2#2",)
    assert index.get_clause("11zz", "9.2#2").other_occurrences == ("9.2",)
    assert not index.get_clause("11zz", "9.2.1").other_occurrences
    record = index.get_clause("11zz", "9.2#2")
    assert "numbers another clause alike: 9.2 " in render_clause(record, record.body, None)


def test_toc_keeps_each_occurrence_with_its_subclauses(index_path: Path) -> None:
    """toc of a reused number lists every occurrence in order; toc of "x#2" lists that occurrence's subtree only."""
    clauses = [Clause("9.2", "Trigger", [11], ["10"], []), Clause("9.2.1", "Function", [11], ["10"], []),
               Clause("9.2#2", "Abort", [12], ["11"], []), Clause("9.2.1#2", "Function", [12], ["11"], []),
               Clause("9.3", "Next", [13], ["12"], [])]
    import_documents(index_path, [ImportedSpec(SpecDocument("IEEE Std 802.11zz-2030", 20, clauses, []), "zz.pdf",
                                               "ab" * 32)])
    index = SpecIndex(index_path)
    assert [record.clause_id for record in index.toc("11zz", prefix="9.2")] == ["9.2", "9.2.1", "9.2#2", "9.2.1#2"]
    assert [record.clause_id for record in index.toc("11zz", prefix="9.2#2")] == ["9.2#2", "9.2.1#2"]
    assert [record.clause_id for record in index.toc("11zz", prefix="9.2.1")] == ["9.2.1", "9.2.1#2"]
