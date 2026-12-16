"""Optional local vector candidates: multilingual-e5-small (ONNX, CPU) over every clause and table of the index.

Only used when IEEE80211_SPEC_VECTOR_DIR names a vector folder and the optional packages are installed
(pip install ".[vectors]": numpy, onnxruntime, tokenizers). Nothing here is needed by the other tools; without the
folder or the packages, searches work as before.

Vector folder layout (the Phase 2 trial layout):
    model/model.onnx, model/tokenizer.json      the embedding model (put there by the user; never downloaded)
    bench/vectors_full.npy, vectors_full.json   vectors and their metadata (no standard text: only doc_id, kind, ref)

The vectors are bound to the index they were built from (index version, rows per standard, SHA-256 of the index
file) and to the model and tokenizer files (SHA-256); anything else is refused. Build or rebuild after every
import, for every imported standard (an amendment such as 11bn included):
    python -m ieee80211_spec.vectors build --data-dir <data folder> --vector-dir <vector folder>
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import threading
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from ieee80211_spec.paths import resolve_index_path
from ieee80211_spec.store import SpecError

VECTOR_DIR_ENV = "IEEE80211_SPEC_VECTOR_DIR"
DIMENSIONS = 384
MAX_TOKENS = 512          # model limit, special tokens included
CHUNK, OVERLAP = 256, 64  # body tokens per window
HEADER_TOKENS = 64        # "passage: " + title, at most
THREADS = max(1, min(4, os.cpu_count() or 1))
VectorHit = tuple[str, str, str, float]  # doc_id, kind, ref, cosine


class VectorUnavailable(Exception):
    """The vector candidates cannot be used; the message says why (no standard text, no query text)."""


def vector_dir() -> Path | None:
    """Return the vector folder from IEEE80211_SPEC_VECTOR_DIR, or None when it is not set."""
    value = os.environ.get(VECTOR_DIR_ENV, "").strip()
    return Path(value) if value else None


def _files(folder: Path) -> dict[str, Path]:
    """Return the files of a vector folder."""
    return {"model": folder / "model" / "model.onnx", "tokenizer": folder / "model" / "tokenizer.json",
            "vectors": folder / "bench" / "vectors_full.npy", "meta": folder / "bench" / "vectors_full.json"}


def sha256_file(path: Path) -> str:
    """Return the SHA-256 of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _connect(db: Path) -> sqlite3.Connection:
    """Open the index read-only (use with contextlib.closing: an open handle locks the file on Windows)."""
    return sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)


def _index_state(connection: sqlite3.Connection) -> dict[str, Any]:
    """Return what vectors are bound to: index / schema version and rows per standard."""
    meta = dict(connection.execute("SELECT key, value FROM meta").fetchall())
    docs = dict(connection.execute("SELECT doc_id, count(*) FROM search_fts GROUP BY doc_id").fetchall())
    return {"index_version": meta.get("index_version"), "schema_version": meta.get("schema_version"), "docs": docs}


def doc_ranges(keys: list[list[str]]) -> dict[str, list[int]]:
    """Return the [first, end) rows of each standard in keys (rows are ordered by standard).

    Raises:
        TypeError: When a key is not a list.
    """
    ranges: dict[str, list[int]] = {}
    for number, key in enumerate(keys):
        ranges.setdefault(key[0], [number, number + 1])[1] = number + 1
    return ranges


def _packages() -> tuple[Any, Any, Any]:
    """Import the optional packages (numpy, onnxruntime, tokenizers).

    Raises:
        VectorUnavailable: When one is missing.
    """
    try:
        import numpy  # pylint: disable=import-outside-toplevel
        import onnxruntime  # pylint: disable=import-outside-toplevel
        from tokenizers import Tokenizer  # pylint: disable=import-outside-toplevel
    except ImportError as error:
        raise VectorUnavailable(f"optional package {error.name or 'unknown'} is not installed "
                                '(pip install ".[vectors]")') from None
    return numpy, onnxruntime, Tokenizer


class Encoder:
    """ONNX e5 encoder: token ids in, L2-normalised vectors out ("query: " / "passage: " prefixes)."""

    def __init__(self, folder: Path) -> None:
        """Load the model and tokenizer of a vector folder.

        Raises:
            VectorUnavailable: When a package or file is missing or unreadable.
        """
        self.np, onnxruntime, tokenizer_class = _packages()
        files = _files(folder)
        try:
            options = onnxruntime.SessionOptions()
            options.intra_op_num_threads = THREADS
            options.inter_op_num_threads = 1
            self.session = onnxruntime.InferenceSession(str(files["model"]), options,
                                                        providers=["CPUExecutionProvider"])
            self.tokenizer = tokenizer_class.from_file(str(files["tokenizer"]))
        except Exception as error:  # pylint: disable=broad-exception-caught
            # onnxruntime and tokenizers raise their own types for missing or damaged files.
            raise VectorUnavailable(f"the model or tokenizer cannot be loaded ({type(error).__name__})") from None
        self.inputs = {item.name for item in self.session.get_inputs()}
        self.bos, self.eos, self.pad = (self.tokenizer.token_to_id(token) for token in ("<s>", "</s>", "<pad>"))
        if None in (self.bos, self.eos, self.pad):
            raise VectorUnavailable("the tokenizer has no <s>, </s> or <pad> token")

    def ids(self, text: str) -> list[int]:
        """Return the token ids of a text, without special tokens."""
        return list(self.tokenizer.encode(text, add_special_tokens=False).ids)

    def embed(self, batch: list[list[int]]) -> Any:
        """Embed sequences of content ids (special tokens are added here); masked mean pooling, L2."""
        np = self.np
        rows = [[self.bos, *ids[:MAX_TOKENS - 2], self.eos] for ids in batch]
        width = max(len(row) for row in rows)
        input_ids = np.full((len(rows), width), self.pad, dtype=np.int64)
        mask = np.zeros((len(rows), width), dtype=np.int64)
        for number, row in enumerate(rows):
            input_ids[number, :len(row)] = row
            mask[number, :len(row)] = 1
        feed = {"input_ids": input_ids, "attention_mask": mask}
        if "token_type_ids" in self.inputs:
            feed["token_type_ids"] = np.zeros_like(input_ids)
        hidden = self.session.run(None, feed)[0]
        if hidden.ndim == 3:
            weights = mask[:, :, None].astype(np.float32)
            hidden = (hidden * weights).sum(axis=1) / np.maximum(weights.sum(axis=1), 1e-9)
        return (hidden / np.maximum(np.linalg.norm(hidden, axis=1, keepdims=True), 1e-12)).astype(np.float32)

    def query(self, text: str) -> Any:
        """Embed one query."""
        return self.embed([self.ids(f"query: {text}")])[0]


def _index_keys(connection: sqlite3.Connection) -> list[list[str]]:
    """Return [doc_id, kind, ref] of every clause and table in vector row order (doc_id, then rowid)."""
    return [list(row) for row in connection.execute("SELECT doc_id, kind, ref FROM search_fts ORDER BY doc_id, rowid")]


def _load(np: Any, files: dict[str, Path], db: Path) -> tuple[dict[str, Any], Any]:
    """Read the metadata and vectors and check them against the index, the model and the tokenizer.

    The rows must be the index's clauses and tables in the same order (else sources would be wrong). The vector
    file's SHA-256 is checked when the metadata has it (vectors built by build(); Phase 2 files do not have it).

    Raises:
        VectorUnavailable: With the reason.
    """
    try:
        meta = json.loads(files["meta"].read_text(encoding="utf-8"))
        with closing(_connect(db)) as connection:
            state = _index_state(connection)
            same_rows = meta.get("keys") == _index_keys(connection)
        if {key: meta.get(key) for key in state} != state or sha256_file(db) != meta["db_sha256"] or not same_rows:
            raise VectorUnavailable("the vectors were built from another index; rebuild them")
        for name in ("model", "tokenizer"):
            if sha256_file(files[name]) != meta[f"{name}_sha256"]:
                raise VectorUnavailable(f"the {name} file differs from the one the vectors were built with")
        if meta.get("vectors_sha256") not in (None, sha256_file(files["vectors"])):
            raise VectorUnavailable("the vector file does not belong to its metadata; rebuild them")
        return meta, np.load(files["vectors"]).astype(np.float32)
    except (OSError, EOFError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError) as error:
        # EOFError: an empty .npy file; ValueError: not JSON, or not an array file.
        raise VectorUnavailable(f"the vector files cannot be read ({type(error).__name__})") from None


class VectorIndex:
    """Vectors of one vector folder, checked against the index, the model and the tokenizer."""

    def __init__(self, folder: Path, db: Path) -> None:
        """Load and check the vectors.

        Raises:
            VectorUnavailable: When a package or file is missing or unreadable, or the vectors do not fit the index,
                the model or the tokenizer (rebuild them).
        """
        np = _packages()[0]
        meta, vectors = _load(np, _files(folder), db)
        try:
            self.keys: list[list[str]] = meta["keys"]
            self.row_start = np.asarray(meta["row_start"], dtype=np.int64)
            self.doc_ranges: dict[str, list[int]] = meta["doc_ranges"]
            segments, rows = int(meta["segments"]), int(meta["rows"])
        except (ValueError, KeyError, TypeError) as error:
            raise VectorUnavailable(f"the vector files cannot be read ({type(error).__name__})") from None
        norms = np.linalg.norm(vectors, axis=1, keepdims=True) if vectors.ndim == 2 else np.zeros(1)
        try:
            consistent = (
                meta.get("variant") == "full" and vectors.shape == (segments, DIMENSIONS)
                and len(self.keys) == len(self.row_start) == rows > 0
                and all(isinstance(key, list) and len(key) == 3 and all(isinstance(part, str) for part in key)
                        for key in self.keys)
                and bool(np.isfinite(vectors).all()) and bool((norms > 0).all())
                and self.row_start[0] == 0 and not (np.diff(self.row_start) <= 0).any()
                and self.row_start[-1] < segments
                and self.doc_ranges == doc_ranges(self.keys))
        except (TypeError, AttributeError, IndexError):
            consistent = False
        if not consistent:
            raise VectorUnavailable("the vector files are inconsistent; rebuild them")
        self.np = np
        self.vectors = vectors / norms  # stored as float16: normalise again for a true cosine
        self.encoder = Encoder(folder)

    def search(self, query: str, doc_id: str = "", top: int = 5) -> list[VectorHit]:
        """Return the best clauses / tables by cosine, the best segment of each; ties keep index order.

        Args:
            query: Query text in any language.
            doc_id: Full designation to restrict to, or "" for all standards.
            top: Maximum hits.

        Returns:
            (doc_id, kind, ref, cosine), best first; empty for a standard without vectors.
        """
        np = self.np
        first, last = (0, len(self.keys)) if not doc_id else tuple(self.doc_ranges.get(doc_id, (0, 0)))
        if last <= first:
            return []
        first_seg = int(self.row_start[first])
        last_seg = int(self.row_start[last]) if last < len(self.keys) else len(self.vectors)
        scores = self.vectors[first_seg:last_seg] @ self.encoder.query(query)
        best = np.maximum.reduceat(scores, self.row_start[first:last] - first_seg)
        hits: list[VectorHit] = []
        for index in np.argsort(-best, kind="stable")[:top]:
            hit_doc, kind, ref = self.keys[first + int(index)]
            hits.append((hit_doc, kind, ref, float(best[index])))
        return hits


_LOCK = threading.Lock()
_CACHE: dict[tuple[str, str], tuple[tuple[tuple[int, int], ...], VectorIndex | str]] = {}


def _stamp(paths: list[Path]) -> tuple[tuple[int, int], ...]:
    """Return size and modification time of files (missing files count as (-1, -1))."""
    stamps = []
    for path in paths:
        try:
            stat = path.stat()
            stamps.append((stat.st_size, stat.st_mtime_ns))
        except OSError:
            stamps.append((-1, -1))
    return tuple(stamps)


def vector_search(db: Path, query: str, doc_id: str = "", top: int = 5) -> list[VectorHit] | None:
    """Return vector candidates, loading the vector folder once and again when one of its files or the index
    changes.

    Args:
        db: Index file the search runs on.
        query: Query text.
        doc_id: Full designation to restrict to, or "".
        top: Maximum hits.

    Returns:
        The hits, or None when IEEE80211_SPEC_VECTOR_DIR is not set.

    Raises:
        VectorUnavailable: When the vectors cannot be used.
    """
    folder = vector_dir()
    if folder is None:
        return None
    _packages()  # checked on every call: installing the packages needs no restart
    key = (str(folder.resolve()), str(db.resolve()))
    stamp = _stamp([*_files(folder).values(), db])
    with _LOCK:
        cached = _CACHE.get(key)
        if cached is None or cached[0] != stamp:
            _CACHE.clear()  # one vector folder in memory at a time (about 0.5 GB)
            try:
                _CACHE[key] = (stamp, VectorIndex(folder, db))
            except VectorUnavailable as error:
                _CACHE[key] = (stamp, str(error))  # the reason only; not loaded again until a file changes
        loaded = _CACHE[key][1]
        if isinstance(loaded, str):
            raise VectorUnavailable(loaded)
        return loaded.search(query, doc_id, top)


def _segments(encoder: Encoder, db: Path) -> tuple[dict[str, Any], list[list[str]], list[list[int]], list[int]]:
    """Read every clause and table of the index and cut it into token windows ("passage: <title>" + body window).

    Returns:
        (index state, keys [doc_id, kind, ref] by row, token ids by segment, first segment of each row).

    Raises:
        VectorUnavailable: When the index cannot be read.
    """
    try:
        with closing(_connect(db)) as connection:
            state = _index_state(connection)
            rows = connection.execute(
                "SELECT doc_id, kind, ref, title, body FROM search_fts ORDER BY doc_id, rowid").fetchall()
    except sqlite3.Error as error:
        raise VectorUnavailable(f"the index cannot be read ({type(error).__name__})") from None
    if len(rows) != sum(state["docs"].values()):
        raise VectorUnavailable("the index changed while it was read; build again")
    keys: list[list[str]] = []
    sequences: list[list[int]] = []
    row_start: list[int] = []
    for doc_id, kind, ref, title, body in rows:
        keys.append([doc_id, kind, ref])
        row_start.append(len(sequences))
        header = encoder.ids(f"passage: {title}")[:HEADER_TOKENS]
        body_ids = encoder.ids(body) if body else []
        sequences += [header + body_ids[start:start + CHUNK]
                      for start in range(0, max(len(body_ids) - OVERLAP, 1), CHUNK - OVERLAP)]
    return state, keys, sequences, row_start


def _embed_all(encoder: Encoder, sequences: list[list[int]], batch_size: int) -> Any:
    """Embed every segment (shortest first, so that a batch has little padding); progress goes to stderr.

    Returns:
        float16 array, one row per segment in segment order.
    """
    np = encoder.np
    embedded = np.zeros((len(sequences), DIMENSIONS), dtype=np.float16)
    order = sorted(range(len(sequences)), key=lambda index: len(sequences[index]))
    for first in range(0, len(order), batch_size):
        chunk = order[first:first + batch_size]
        embedded[chunk] = encoder.embed([sequences[index] for index in chunk]).astype(np.float16)
        if (first + len(chunk)) // 1000 > first // 1000:
            print(f"{first + len(chunk)} / {len(sequences)} segments", file=sys.stderr, flush=True)
    return embedded


def build(db: Path, folder: Path, batch_size: int = 16) -> dict[str, Any]:
    """Embed every clause and table of the index ("passage: <title>" plus 256-token body windows, 64 overlap) and
    write bench/vectors_full.npy and .json (vectors, keys and hashes; no standard text). Takes about half an hour
    per 30,000 segments on 4 CPU threads.

    Returns:
        The metadata written, without the per-row lists.

    Raises:
        VectorUnavailable: When a package or the model is missing, or the index cannot be read.
    """
    started = time.perf_counter()
    files = _files(folder)
    inputs = (db, files["model"], files["tokenizer"])
    try:
        hashes = [sha256_file(path) for path in inputs]  # before the model is loaded and the index read
    except OSError as error:
        raise VectorUnavailable(f"a model, tokenizer or index file cannot be read ({type(error).__name__})") from None
    encoder = Encoder(folder)
    state, keys, sequences, row_start = _segments(encoder, db)
    embedded = _embed_all(encoder, sequences, batch_size)
    if [sha256_file(path) for path in inputs] != hashes:
        raise VectorUnavailable("the index, model or tokenizer changed during the build; build again")
    files["vectors"].parent.mkdir(parents=True, exist_ok=True)
    temporary = files["vectors"].with_suffix(".tmp.npy")
    encoder.np.save(temporary, embedded)
    meta = {"variant": "full", "db_sha256": hashes[0], **state, "model_sha256": hashes[1],
            "tokenizer_sha256": hashes[2], "vectors_sha256": sha256_file(temporary), "chunk_tokens": CHUNK,
            "overlap_tokens": OVERLAP, "rows": len(keys), "segments": len(sequences),
            "build_s": round(time.perf_counter() - started, 1),
            "keys": keys, "row_start": row_start, "doc_ranges": doc_ranges(keys)}
    meta_temporary = files["meta"].with_suffix(".tmp")
    meta_temporary.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    # Old metadata goes first: if a step below fails, the folder has no metadata (refused, "cannot be read") rather
    # than old metadata next to new vectors; the new metadata names its vector file's SHA-256.
    files["meta"].unlink(missing_ok=True)
    os.replace(temporary, files["vectors"])
    os.replace(meta_temporary, files["meta"])
    return {key: value for key, value in meta.items() if key not in ("keys", "row_start")}


def main(argv: list[str] | None = None) -> int:
    """Command line: build the vectors of an index, or check that a vector folder fits it."""
    parser = argparse.ArgumentParser(prog="python -m ieee80211_spec.vectors", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["build", "check"])
    parser.add_argument("--data-dir", help="data folder holding the index (default: $IEEE80211_SPEC_DATA)")
    parser.add_argument("--vector-dir", type=Path, help=f"vector folder (default: ${VECTOR_DIR_ENV})")
    parser.add_argument("--batch", type=int, default=16, help="segments per model call (build)")
    args = parser.parse_args(argv)
    try:
        db = resolve_index_path(args.data_dir)
        folder = args.vector_dir or vector_dir()
        if folder is None:
            raise VectorUnavailable(f"give --vector-dir or set {VECTOR_DIR_ENV}")
        if args.command == "build":
            print(json.dumps(build(db, folder, max(1, args.batch)), ensure_ascii=False, indent=1))
        else:
            index = VectorIndex(folder, db)
            print(f"OK: {len(index.keys)} clauses and tables, {len(index.vectors)} segments fit {db}")
    except (VectorUnavailable, SpecError, OSError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
