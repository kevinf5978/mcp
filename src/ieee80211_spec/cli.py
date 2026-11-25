"""Command line for importing IEEE 802.11 PDFs and querying the local index.

The data folder (index file) comes from --data-dir or the IEEE80211_SPEC_DATA environment variable; nothing
about the user's machine is built in. Source PDFs are only read; imported text stays in the data folder.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import os
import sys
from pathlib import Path

from pdfplumber.utils.exceptions import MalformedPDFException, PdfminerException

from ieee80211_spec.document import DocumentBuilder
from ieee80211_spec.pdf_layout import read_pdf
from ieee80211_spec.render import render_clause, render_hits, render_specs, render_table, render_toc
from ieee80211_spec.store import ImportedSpec, SpecError, SpecIndex, import_documents, page_text

DATA_DIR_ENV = "IEEE80211_SPEC_DATA"
INDEX_FILE = Path("index") / "ieee80211_spec.sqlite"
PROGRESS_EVERY = 250


def resolve_index_path(data_dir: str | None) -> Path:
    """Return the index file path from --data-dir or the environment.

    Args:
        data_dir: Value of --data-dir, or None.

    Returns:
        Absolute path of the index file inside the data folder.

    Raises:
        SpecError: When neither --data-dir nor the environment variable is set.
    """
    folder = data_dir or os.environ.get(DATA_DIR_ENV)
    if not folder:
        raise SpecError(
            f"No data folder. Pass --data-dir <folder> or set the {DATA_DIR_ENV} environment variable "
            "to a folder outside any git repository."
        )
    return Path(folder).expanduser().resolve() / INDEX_FILE


def sha256_of(path: Path) -> str:
    """Return the SHA-256 hex digest of a file.

    Args:
        path: File to hash.

    Returns:
        Hex digest.
    """
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def parse_pdf(pdf_path: Path, doc_id: str | None) -> ImportedSpec:
    """Parse one PDF into an ImportedSpec, reporting progress on stderr (page counts only).

    Args:
        pdf_path: Source PDF.
        doc_id: Designation override, or None to detect it from the page headers.

    Returns:
        The parsed standard with its file name and hash.

    Raises:
        SpecError: When the file is missing or unreadable, or no designation / clause is found. The parser's
            own message is not shown because it can contain document text.
    """
    if not pdf_path.is_file():
        raise SpecError(f"PDF not found: {pdf_path}")
    builder = DocumentBuilder()
    try:
        for layout in read_pdf(pdf_path):
            builder.add_page(layout)
            if layout.pdf_page % PROGRESS_EVERY == 0:
                print(f"{pdf_path.name}: {layout.pdf_page} pages read", file=sys.stderr)
        file_sha256 = sha256_of(pdf_path)
    except (PdfminerException, MalformedPDFException) as error:
        raise SpecError(
            f"Cannot read {pdf_path.name} as a PDF ({type(error).__name__}). "
            "Check that it is a complete, unencrypted PDF; the existing index was not changed."
        ) from error
    except OSError as error:
        raise SpecError(f"Cannot read {pdf_path}: {error.strerror}.") from error
    try:
        document = builder.build(doc_id)
    except ValueError as error:
        raise SpecError(f"{pdf_path.name}: {error} The existing index was not changed.") from error
    return ImportedSpec(document=document, file_name=pdf_path.name, file_sha256=file_sha256)


def build_parser() -> argparse.ArgumentParser:
    """Create the argument parser.

    Returns:
        Parser with the import, list-specs, toc, get-clause, get-table and search commands.
    """
    parser = argparse.ArgumentParser(prog="ieee80211-spec", description=__doc__)
    parser.add_argument("--data-dir", help=f"data folder holding the index (default: ${DATA_DIR_ENV})")
    commands = parser.add_subparsers(dest="command", required=True)

    importer = commands.add_parser("import", help="import (or re-import) standard PDFs into the index")
    importer.add_argument("pdfs", nargs="+", type=Path, help="IEEE 802.11 PDF files")
    importer.add_argument("--doc-id", help="designation to use (only with one PDF); default: from page headers")

    commands.add_parser("list-specs", help="list imported standards")

    toc = commands.add_parser("toc", help="list clauses of a standard")
    toc.add_argument("spec", help='standard, e.g. "802.11-2024" or "11be"')
    toc.add_argument("--clause", help="only this clause and its subclauses, e.g. 27.3.21")
    toc.add_argument("--depth", type=int, help="maximum number of clause number parts")

    clause = commands.add_parser("get-clause", help="show one clause")
    clause.add_argument("spec")
    clause.add_argument("clause", help="clause number, e.g. 27.3.21.4.3")
    clause.add_argument("--max-chars", type=int, default=6000, help="characters per part (default 6000)")
    clause.add_argument("--cursor", help="cursor printed at the end of the previous part")

    table = commands.add_parser("get-table", help="show one table")
    table.add_argument("spec")
    table.add_argument("table", help="table number, e.g. 27-56")

    search = commands.add_parser("search", help="full-text search (2-5 English keywords; all must occur)")
    search.add_argument("query", nargs="+")
    search.add_argument("--spec", help="restrict to one standard")
    search.add_argument("--limit", type=int, default=10, help="hits per page (1-50, default 10)")
    search.add_argument("--cursor", help="cursor printed at the end of the previous page of the same search")
    return parser


def run(argv: list[str]) -> str:
    """Execute one command and return its output text.

    Args:
        argv: Command-line arguments without the program name.

    Returns:
        Text to print on stdout.

    Raises:
        SpecError: For user errors (missing data folder, unknown standard, clause or table, ...).
    """
    args = build_parser().parse_args(argv)
    index_path = resolve_index_path(args.data_dir)
    if args.command == "import":
        if args.doc_id and len(args.pdfs) > 1:
            raise SpecError("--doc-id can only be used when importing one PDF.")
        imports = [parse_pdf(pdf_path, args.doc_id) for pdf_path in args.pdfs]
        import_documents(index_path, imports)
        return "\n".join(
            f"Imported {item.document.doc_id} from {item.file_name}: {item.document.page_count} pages, "
            f"{len(item.document.clauses)} clauses, {len(item.document.tables)} tables"
            for item in imports
        )
    index = SpecIndex(index_path)
    if args.command == "list-specs":
        return render_specs(index.list_specs())
    if args.command == "toc":
        return render_toc(index.toc(args.spec, args.clause, args.depth))
    if args.command == "get-clause":
        record = index.get_clause(args.spec, args.clause)
        body_page, next_cursor = page_text(record, args.cursor, args.max_chars)
        return render_clause(record, body_page, next_cursor)
    if args.command == "get-table":
        return render_table(index.get_table(args.spec, args.table))
    return render_hits(index.search(" ".join(args.query), args.spec, args.limit, args.cursor))


def main(argv: list[str] | None = None) -> int:
    """Command-line entry point.

    Args:
        argv: Arguments without the program name (default: sys.argv[1:]).

    Returns:
        Process exit code: 0 on success, 2 on a user error.
    """
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        print(run(sys.argv[1:] if argv is None else argv))
    except SpecError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
