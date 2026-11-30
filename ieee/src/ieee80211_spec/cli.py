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
from ieee80211_spec.limits import check_sources, export_dataset, load_sources, record_sha256
from ieee80211_spec.pdf_layout import read_pdf
from ieee80211_spec.render import (render_clause, render_hits, render_specs, render_table, render_toc,
                                   render_toc_page)
from ieee80211_spec.store import ImportedSpec, SpecError, SpecIndex, import_documents, page_text

DATA_DIR_ENV = "IEEE80211_SPEC_DATA"
INDEX_FILE = Path("index") / "ieee80211_spec.sqlite"
PROGRESS_EVERY = 250
TOC_PAGE_ENTRIES = 250
TOC_PAGE_CHARS = 20000


def resolve_data_dir(data_dir: str | None) -> Path:
    """Return the data folder from --data-dir or the environment.

    Args:
        data_dir: Value of --data-dir, or None.

    Returns:
        Absolute path of the data folder.

    Raises:
        SpecError: When neither --data-dir nor the environment variable is set.
    """
    folder = data_dir or os.environ.get(DATA_DIR_ENV)
    if not folder:
        raise SpecError(
            f"No data folder. Pass --data-dir <folder> or set the {DATA_DIR_ENV} environment variable "
            "to a folder outside any git repository."
        )
    return Path(folder).expanduser().resolve()


def resolve_index_path(data_dir: str | None) -> Path:
    """Return the index file path inside the data folder.

    Args:
        data_dir: Value of --data-dir, or None.

    Returns:
        Absolute path of the index file.

    Raises:
        SpecError: When neither --data-dir nor the environment variable is set.
    """
    return resolve_data_dir(data_dir) / INDEX_FILE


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
    toc.add_argument("--max-entries", type=int,
                     help=f"page the list: clauses per page (default when paging: {TOC_PAGE_ENTRIES}); "
                          "without this or --cursor the whole list is printed")
    toc.add_argument("--cursor", help="cursor printed at the end of the previous page of the same list")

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

    for name, help_text in (("limits-check", "validate the limits sources, verifications and coverage"),
                            ("limits-export", "write the limits dataset JSON (draft, or --release)")):
        limits_command = commands.add_parser(name, help=help_text)
        limits_command.add_argument("--limits-dir", type=Path, default=Path("limits"),
                                    help="folder with dataset.json and records/ (default: ./limits)")
        limits_command.add_argument("--coverage", type=Path, help="coverage list (default: <limits-dir>/coverage.json)")
        limits_command.add_argument("--verification-dir", type=Path,
                                    help="verification records (default: <data folder>/verification)")
        if name == "limits-export":
            limits_command.add_argument("--out", type=Path,
                                        help="output file (default: <data folder>/export/ieee80211_limits.json)")
            limits_command.add_argument("--release", action="store_true",
                                        help="write release_status released; refused while any coverage item is open")
    record_hash = commands.add_parser("limits-hash", help="print a record's content hash (for verification records)")
    record_hash.add_argument("record_id")
    record_hash.add_argument("--limits-dir", type=Path, default=Path("limits"))
    return parser


def run_limits(args: argparse.Namespace) -> str:
    """Execute a limits-* command.

    Args:
        args: Parsed arguments of limits-check, limits-export or limits-hash.

    Returns:
        Text to print on stdout.

    Raises:
        SpecError: For invalid sources or verifications, a refused release, or an unknown record id.
    """
    if args.command == "limits-hash":
        records = [record for record in load_sources(args.limits_dir)["records"]
                   if isinstance(record, dict) and record.get("id") == args.record_id]
        if len(records) != 1:
            raise SpecError(f"Record {args.record_id} found {len(records)} times in {args.limits_dir}; expected once.")
        return record_sha256(records[0])
    data_dir = resolve_data_dir(args.data_dir)
    coverage_path = args.coverage or args.limits_dir / "coverage.json"
    verification_dir = args.verification_dir or data_dir / "verification"
    if args.command == "limits-export":
        output_path = args.out or data_dir / "export" / "ieee80211_limits.json"
        count, gaps = export_dataset(args.limits_dir, coverage_path, verification_dir, output_path, args.release)
        state = "released" if args.release else f"draft ({len(gaps)} coverage items still open)"
        return f"Wrote {count} records to {output_path}: {state}"
    dataset, coverage, gaps = check_sources(args.limits_dir, coverage_path, verification_dir, release=False)
    lines = [f"{len(dataset['records'])} records valid; coverage: {len(coverage['items'])} items, "
             f"{len(gaps)} still open"]
    return "\n".join(lines + gaps)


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
    if args.command.startswith("limits-"):
        return run_limits(args)
    index_path = resolve_index_path(args.data_dir)
    if args.command == "import":
        return run_import(args, index_path)
    return run_query(args, SpecIndex(index_path))


def run_import(args: argparse.Namespace, index_path: Path) -> str:
    """Parse the given PDFs and add them to the index.

    Args:
        args: Parsed arguments of the import command.
        index_path: Index file path.

    Returns:
        One summary line per imported standard.

    Raises:
        SpecError: For --doc-id with several PDFs, unreadable PDFs, or index write failures.
    """
    if args.doc_id and len(args.pdfs) > 1:
        raise SpecError("--doc-id can only be used when importing one PDF.")
    imports = [parse_pdf(pdf_path, args.doc_id) for pdf_path in args.pdfs]
    import_documents(index_path, imports)
    return "\n".join(
        f"Imported {item.document.doc_id} from {item.file_name}: {item.document.page_count} pages, "
        f"{len(item.document.clauses)} clauses, {len(item.document.tables)} tables"
        for item in imports
    )


def run_query(args: argparse.Namespace, index: SpecIndex) -> str:
    """Execute a read-only query command.

    Args:
        args: Parsed arguments of list-specs, toc, get-clause, get-table or search.
        index: The index to query.

    Returns:
        Rendered answer text.
    """
    if args.command == "list-specs":
        return render_specs(index.list_specs())
    if args.command == "toc":
        if args.cursor is None and args.max_entries is None:
            return render_toc(index.toc(args.spec, args.clause, args.depth))
        return render_toc_page(index.toc_page(args.spec, args.clause, args.depth, cursor=args.cursor,
                                              max_entries=args.max_entries or TOC_PAGE_ENTRIES,
                                              max_chars=TOC_PAGE_CHARS))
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
