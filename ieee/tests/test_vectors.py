"""Tests for the optional vector folder (vectors.py).

The cache and error paths use stand-ins and need no optional package. Building, checking and searching real vector
files need numpy (pip install ".[vectors]"); the model is replaced by a small word-count encoder with one dimension
per distinct word (no hashing, so no two words share a dimension), so no model file is read and nothing is
downloaded. Those tests are skipped without numpy.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from ieee80211_spec import vectors
from ieee80211_spec.document import Clause, SpecDocument
from ieee80211_spec.store import ImportedSpec, import_documents

ZZ, YY = "IEEE Std 802.11zz-2030", "IEEE Std 802.11yy-2031"
VOCABULARY: dict[str, int] = {}  # word -> dimension, shared by build and search; emptied per test


@pytest.fixture(autouse=True)
def fresh_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test starts with an empty vector cache and vocabulary, and without the setting."""
    monkeypatch.setattr(vectors, "_CACHE", {})
    monkeypatch.delenv(vectors.VECTOR_DIR_ENV, raising=False)
    VOCABULARY.clear()


def make_index(path: Path, extra: str = "") -> Path:
    """Write a two-standard index; extra changes one body (another index)."""
    def spec(doc_id: str, clauses: list[Clause]) -> ImportedSpec:
        """Wrap clauses as an imported standard."""
        return ImportedSpec(SpecDocument(doc_id, 10, clauses, []), "x.pdf", "ab" * 32)
    long_body = [" ".join(["filler"] * 600) + " punctured preamble"]
    import_documents(path, [
        spec(ZZ, [Clause("9.2", "Preamble puncturing", [1], ["1"], ["punctured preamble pattern" + extra]),
                  Clause("9.3", "Spectral mask", [2], ["2"], ["transmit spectral mask"]),
                  Clause("9.4", "Long clause", [3], ["3"], long_body),
                  Clause("9.5", "Twin", [4], ["4"], ["twin text"]),
                  Clause("9.6", "Twin", [4], ["4"], ["twin text"])]),
        spec(YY, [Clause("5.1", "Preamble puncturing", [1], ["1"], ["punctured preamble in yy"])]),
    ])
    return path


def make_folder(folder: Path) -> Path:
    """Create a vector folder with stand-in model and tokenizer files."""
    (folder / "model").mkdir(parents=True)
    (folder / "model" / "model.onnx").write_bytes(b"model")
    (folder / "model" / "tokenizer.json").write_bytes(b"tokenizer")
    return folder


def test_unset_setting_means_no_vectors(tmp_path: Path) -> None:
    """Without IEEE80211_SPEC_VECTOR_DIR nothing is loaded."""
    assert vectors.vector_dir() is None
    assert vectors.vector_search(tmp_path / "spec.sqlite", "query") is None


def test_missing_package_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing optional package names itself and how to install it."""
    monkeypatch.setenv(vectors.VECTOR_DIR_ENV, str(tmp_path))
    monkeypatch.setitem(sys.modules, "numpy", None)
    with pytest.raises(vectors.VectorUnavailable, match=r"numpy is not installed \(pip install"):
        vectors.vector_search(tmp_path / "spec.sqlite", "query")


def test_loader_is_cached_and_reloaded_after_a_change(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One load per file state; a changed file loads again; a failed load is kept (its reason only) until a file
    changes."""
    loads: list[str] = []

    class FakeIndex:
        """Stands in for VectorIndex."""

        def __init__(self, folder: Path, db: Path) -> None:
            """Count the load; fail when the folder holds a file named broken."""
            loads.append(str(folder))
            if (folder / "broken").exists():
                raise vectors.VectorUnavailable("the vector files are inconsistent; rebuild them")
            self.db = db

        def search(self, query: str, doc_id: str = "", top: int = 5) -> list[vectors.VectorHit]:
            """Echo the arguments as one hit."""
            return [(doc_id or ZZ, "clause", query, float(top))]

    folder = make_folder(tmp_path / "vec")
    db = tmp_path / "spec.sqlite"
    db.write_bytes(b"db")
    monkeypatch.setenv(vectors.VECTOR_DIR_ENV, str(folder))
    monkeypatch.setattr(vectors, "_packages", lambda: (None, None, None))
    monkeypatch.setattr(vectors, "VectorIndex", FakeIndex)
    assert vectors.vector_search(db, "9.2", "", 3) == [(ZZ, "clause", "9.2", 3.0)]
    assert vectors.vector_search(db, "9.3", YY) == [(YY, "clause", "9.3", 5.0)]
    assert len(loads) == 1
    (folder / "model" / "tokenizer.json").write_bytes(b"tokenizer, another version")
    vectors.vector_search(db, "9.2")
    db.write_bytes(b"db, imported again")
    vectors.vector_search(db, "9.2")
    assert len(loads) == 3
    (folder / "broken").write_bytes(b"")
    (folder / "model" / "model.onnx").write_bytes(b"model 2")
    for _ in range(2):
        with pytest.raises(vectors.VectorUnavailable, match="inconsistent"):
            vectors.vector_search(db, "9.2")
    assert len(loads) == 4
    cache = vectors._CACHE  # pylint: disable=protected-access
    assert all(isinstance(entry[1], (str, FakeIndex)) for entry in cache.values())  # a reason, not an exception


def test_check_command_without_folder(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The command line says how to name the vector folder."""
    db = make_index(tmp_path / "data" / "spec.sqlite")
    assert vectors.main(["check", "--data-dir", str(db.parent)]) == 2
    assert vectors.VECTOR_DIR_ENV in capsys.readouterr().err


class WordEncoder:
    """Stand-in for the ONNX encoder: one token per word, one dimension per distinct word ("query:" and "passage:"
    left out), vectors are normalised word counts."""

    def __init__(self, _folder: Path) -> None:
        """Use numpy (the test is skipped without it)."""
        self.np = pytest.importorskip("numpy")

    def ids(self, text: str) -> list[int]:
        """One id per word; a new word gets the next free dimension."""
        words = [word.lower() for word in text.split() if word not in ("query:", "passage:")]
        for word in words:
            VOCABULARY.setdefault(word, len(VOCABULARY))
        assert len(VOCABULARY) < vectors.DIMENSIONS
        return [VOCABULARY[word] for word in words]

    def embed(self, batch: list[list[int]]) -> Any:
        """Normalised word counts."""
        out = self.np.zeros((len(batch), vectors.DIMENSIONS), dtype=self.np.float32)
        for row, ids in enumerate(batch):
            for token in ids or [vectors.DIMENSIONS - 1]:
                out[row, token] += 1
        return out / self.np.linalg.norm(out, axis=1, keepdims=True)

    def query(self, text: str) -> Any:
        """Embed one query."""
        return self.embed([self.ids(text)])[0]


@pytest.fixture(name="built")
def fixture_built(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """Build vectors of the synthetic index with the stand-in encoder; returns (folder, index)."""
    pytest.importorskip("numpy")
    monkeypatch.setattr(vectors, "Encoder", WordEncoder)
    monkeypatch.setattr(vectors, "_packages", lambda: (pytest.importorskip("numpy"), None, None))
    folder = make_folder(tmp_path / "vec")
    db = make_index(tmp_path / "data" / "spec.sqlite")
    summary = vectors.build(db, folder)
    assert summary["rows"] == 6 and summary["segments"] == 8  # 602 body words: three windows
    assert "keys" not in summary and str(tmp_path) not in json.dumps(summary) and summary["vectors_sha256"]
    return folder, db


def test_build_and_search(built: tuple[Path, Path]) -> None:
    """Each clause once, scored by its best window; the spec filter keeps one standard; equal scores keep order."""
    folder, db = built
    index = vectors.VectorIndex(folder, db)
    hits = index.search("punctured preamble", top=10)
    # 9.2: preamble 2, punctured 1 of 6 words (cosine 0.750); 5.1: the same of 7 words (0.707).
    assert [hit[:3] for hit in hits][:2] == [(ZZ, "clause", "9.2"), (YY, "clause", "5.1")]
    assert hits[0][3] == pytest.approx(0.75, abs=2e-3) and hits[1][3] == pytest.approx(2 ** -0.5, abs=2e-3)
    assert len({hit[:3] for hit in hits}) == len(hits) == 6
    twins = index.search("twin text", top=2)
    assert [hit[:3] for hit in twins] == [(ZZ, "clause", "9.5"), (ZZ, "clause", "9.6")]
    assert twins[0][3] == twins[1][3]
    assert [hit[:3] for hit in index.search("punctured preamble", YY)] == [(YY, "clause", "5.1")]
    assert not index.search("anything", "IEEE Std 802.11qq-2040")
    meta = json.loads((folder / "bench" / "vectors_full.json").read_text(encoding="utf-8"))
    assert meta["doc_ranges"] == {YY: [0, 1], ZZ: [1, 6]} and meta["variant"] == "full"


def test_phase2_metadata_without_vector_hash_is_accepted(built: tuple[Path, Path]) -> None:
    """Metadata written before vectors_sha256 existed (Phase 2) still loads."""
    folder, db = built
    meta_path = folder / "bench" / "vectors_full.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    del meta["vectors_sha256"]
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    assert len(vectors.VectorIndex(folder, db).keys) == 6


def test_model_change_during_build_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A model replaced while the vectors are computed stops the build; nothing is written."""
    pytest.importorskip("numpy")
    folder = make_folder(tmp_path / "vec")
    db = make_index(tmp_path / "data" / "spec.sqlite")

    def embed_all(_encoder: Any, _sequences: list[list[int]], _batch: int) -> None:
        """Replace the model file in the middle of the build (no vectors: the build must stop before using them)."""
        (folder / "model" / "model.onnx").write_bytes(b"another model")

    monkeypatch.setattr(vectors, "Encoder", WordEncoder)
    monkeypatch.setattr(vectors, "_embed_all", embed_all)
    with pytest.raises(vectors.VectorUnavailable, match="changed during the build"):
        vectors.build(db, folder)
    assert not (folder / "bench").exists()


@pytest.mark.parametrize(("change", "message"), [
    ("model", "model file differs"),
    ("index", "another index"),
    ("order", "another index"),
    ("keys", "another index"),
    ("vectors", "does not belong to its metadata"),
    ("variant", "inconsistent"),
    ("segments", "inconsistent"),
    ("ranges", "inconsistent"),
    ("nan", "inconsistent"),
    ("json", "cannot be read"),
    ("empty", "cannot be read"),
    ("missing", "cannot be read"),
])
def test_unfit_vectors_are_refused(built: tuple[Path, Path], change: str, message: str) -> None:
    """Vectors that do not fit the index, the model or themselves are refused with the reason."""
    np = pytest.importorskip("numpy")
    folder, db = built
    meta_path, array_path = folder / "bench" / "vectors_full.json", folder / "bench" / "vectors_full.npy"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta.pop("vectors_sha256")  # Phase 2 format: the array checks below must hold without the file hash
    if change == "model":
        (folder / "model" / "model.onnx").write_bytes(b"other model")
    elif change == "index":
        make_index(db, " changed")
    elif change in ("nan", "vectors"):
        array = np.load(array_path)
        array[0, 0] = np.nan if change == "nan" else array[0, 0] + 1
        np.save(array_path, array)
        if change == "vectors":
            meta["vectors_sha256"] = "0" * 64
    elif change == "json":
        meta_path.write_text("{", encoding="utf-8")
    elif change == "empty":
        array_path.write_bytes(b"")
    elif change == "missing":
        array_path.unlink()
    elif change == "order":  # same rows and shape, two keys swapped: the sources would be wrong
        meta["keys"][1], meta["keys"][2] = meta["keys"][2], meta["keys"][1]
    else:
        meta.update({"variant": {"variant": "short"}, "segments": {"segments": 9},
                     "ranges": {"doc_ranges": {ZZ: [0, 6]}}, "keys": {"keys": [[ZZ, "clause"]] * 6}}[change])
    if change != "json":
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
    with pytest.raises(vectors.VectorUnavailable, match=message):
        vectors.VectorIndex(folder, db)
