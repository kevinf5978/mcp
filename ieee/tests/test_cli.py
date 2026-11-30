"""Tests for the command line (cli.py) with synthetic PDFs layouts."""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from ieee80211_spec import cli
from ieee80211_spec.limits import record_sha256
from ieee80211_spec.paths import INDEX_FILE
from ieee80211_spec.pdf_layout import PageLayout
from ieee80211_spec.render import render_table
from ieee80211_spec.store import TableRecord
from tests.conftest import make_page
from tests.test_limits import make_sources, verified_record


def fake_layouts(_pdf_path: Path) -> Iterator[PageLayout]:
    """Stand in for read_pdf(): two pages with a clause, a long body and a table containing a pipe."""
    long_body = [(80 + index, f"body line {index:03d} about the spectral mask", False) for index in range(60)]
    yield make_page(10, [(70, "9.2 Mask rules", True), *long_body])
    yield make_page(11, [(70, "Table 9-7—Allowed values", True)],
                    tables=[(90, [["Kind", "Limit"], ["spectral A|B", "–5"]])])


@pytest.fixture(name="data_dir")
def fixture_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return a data folder set through the environment, with read_pdf replaced by fake layouts."""
    monkeypatch.setenv(cli.DATA_DIR_ENV, str(tmp_path / "data"))
    monkeypatch.setattr(cli, "read_pdf", fake_layouts)
    return tmp_path / "data"


def import_fake(tmp_path: Path) -> str:
    """Import one fake PDF and return the command output."""
    pdf_path = tmp_path / "zz.pdf"
    pdf_path.write_bytes(b"%PDF-fake")
    return cli.run(["import", str(pdf_path)])


def test_missing_data_dir_explains_fix(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Without --data-dir or the environment variable, the error names both options."""
    monkeypatch.delenv(cli.DATA_DIR_ENV, raising=False)
    assert cli.main(["list-specs"]) == 2
    assert "--data-dir" in capsys.readouterr().err


def test_import_list_toc_table_and_search(data_dir: Path, tmp_path: Path) -> None:
    """Import reports counts; the query commands return sourced text."""
    assert "IEEE Std 802.11zz-2030" in import_fake(tmp_path)
    assert (data_dir / INDEX_FILE).is_file()
    assert "1 clauses, 1 tables" in cli.run(["list-specs"])
    assert "9.2 Mask rules [PDF p10 (printed 9)]" in cli.run(["toc", "11zz"])
    table_text = cli.run(["get-table", "11zz", "9-7"])
    assert "Table 9-7 Allowed values (clause 9.2) [PDF p11 (printed 10)]" in table_text
    assert "| spectral A\\|B | –5 |" in table_text
    assert "1. IEEE Std 802.11zz-2030, clause 9.2 Mask rules" in cli.run(["search", "spectral", "mask"])
    assert cli.run(["search", "nothing", "here"]).startswith("No match")


def test_reimport_from_another_file_is_reported(data_dir: Path, tmp_path: Path) -> None:
    """Replacing a standard with a file of another name says so; re-importing the same file does not."""
    import_fake(tmp_path)
    assert data_dir.is_dir()
    assert "replaced" not in import_fake(tmp_path)
    other = tmp_path / "other.pdf"
    other.write_bytes(b"%PDF-fake")
    assert "It replaced the earlier import from zz.pdf" in cli.run(["import", str(other)])


def test_get_clause_pages_through_long_text(data_dir: Path, tmp_path: Path) -> None:
    """A long clause is returned in parts; following the cursors returns every line exactly once."""
    import_fake(tmp_path)
    assert data_dir.is_dir()
    seen: list[str] = []
    args = ["get-clause", "11zz", "9.2", "--max-chars", "500"]
    while True:
        output = cli.run(args)
        body, _, hint = output.partition("[Truncated. Request the next part with cursor ")
        assert ("[Incomplete: the clause continues" in output) == bool(hint)
        seen += [line for line in body.splitlines() if line.startswith("body line")]
        if not hint:
            break
        args = ["get-clause", "11zz", "9.2", "--max-chars", "500", "--cursor", hint.rstrip("]\n")]
    assert seen == [f"body line {index:03d} about the spectral mask" for index in range(60)]


def test_user_errors_exit_with_code_2(data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Unknown clause, --doc-id with several PDFs and a missing PDF are reported, not raised."""
    import_fake(tmp_path)
    assert data_dir.is_dir()
    assert cli.main(["get-clause", "11zz", "9.9"]) == 2
    assert "Clause 9.9" in capsys.readouterr().err
    assert cli.main(["import", "a.pdf", "b.pdf", "--doc-id", "X"]) == 2
    assert "--doc-id" in capsys.readouterr().err
    assert cli.main(["import", str(tmp_path / "missing.pdf")]) == 2
    assert "PDF not found" in capsys.readouterr().err


def test_relative_data_dir_and_unreadable_pdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A relative --data-dir works for import and queries; a file that is not a PDF gives a fix hint."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(cli.DATA_DIR_ENV, raising=False)
    not_pdf = tmp_path / "broken.pdf"
    not_pdf.write_bytes(b"not a pdf at all")
    assert cli.main(["--data-dir", "data", "import", str(not_pdf)]) == 2
    assert "Cannot read broken.pdf as a PDF" in capsys.readouterr().err
    monkeypatch.setattr(cli, "read_pdf", fake_layouts)
    pdf_path = tmp_path / "zz.pdf"
    pdf_path.write_bytes(b"%PDF-fake")
    assert cli.main(["--data-dir", "data", "import", "zz.pdf"]) == 0
    capsys.readouterr()
    assert cli.main(["--data-dir", "data", "get-clause", "11zz", "9.2"]) == 0
    assert "clause 9.2 Mask rules" in capsys.readouterr().out


def test_search_pages_with_cursor(data_dir: Path, tmp_path: Path) -> None:
    """The search command prints a cursor when more hits exist; the next page continues the numbering."""
    import_fake(tmp_path)
    assert data_dir.is_dir()
    first = cli.run(["search", "spectral", "--limit", "1"])
    assert first.startswith("1. ")
    cursor = first.split("cursor ")[-1].rstrip("]")
    second = cli.run(["search", "spectral", "--limit", "1", "--cursor", cursor])
    assert second.startswith("2. ")
    assert "More results" not in second
    assert first.splitlines()[0][3:] != second.splitlines()[0][3:]


def test_failed_import_leaves_previous_index_unchanged(
    data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A PDF without any clause heading is refused; the earlier index and its answers stay the same."""
    import_fake(tmp_path)
    index_file = data_dir / INDEX_FILE
    before = index_file.read_bytes()
    answer_before = cli.run(["get-clause", "11zz", "9.2"])

    def headings_missing(_pdf_path: Path) -> Iterator[PageLayout]:
        """Pages without any recognised heading."""
        yield make_page(1, [(70, "plain text", False)])

    monkeypatch.setattr(cli, "read_pdf", headings_missing)
    pdf_path = tmp_path / "zz.pdf"
    assert cli.main(["import", str(pdf_path)]) == 2
    assert "existing index was not changed" in capsys.readouterr().err
    assert index_file.read_bytes() == before
    assert cli.run(["get-clause", "11zz", "9.2"]) == answer_before


def test_limits_commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """limits-check reports open items, limits-export writes a draft to the data folder, release is refused."""
    gap = verified_record("ms", status="missing_source", reason="source_row_missing", limit=None,
                          evaluation=None, requirement_level=None)
    limits_dir, coverage_path, verification_dir = make_sources(tmp_path / "src", verified_record(), gap)
    monkeypatch.setenv(cli.DATA_DIR_ENV, str(tmp_path / "data"))
    common = ["--limits-dir", str(limits_dir), "--coverage", str(coverage_path),
              "--verification-dir", str(verification_dir)]
    report = cli.run(["limits-check", *common])
    assert report.startswith("2 records valid; coverage: 2 items, 1 still open")
    assert "ms: status missing_source" in report
    assert "draft (1 coverage items still open)" in cli.run(["limits-export", *common])
    assert (tmp_path / "data" / "export" / "ieee80211_limits.json").is_file()
    assert cli.main(["limits-export", *common, "--release"]) == 2
    assert "Release refused" in capsys.readouterr().err
    record_hash = cli.run(["limits-hash", "11ax.evm.su_mu.mcs9", "--limits-dir", str(limits_dir)])
    assert record_hash == record_sha256(verified_record())
    assert cli.main(["limits-hash", "absent", "--limits-dir", str(limits_dir)]) == 2
    assert "found 0 times" in capsys.readouterr().err


def test_limits_check_reports_malformed_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Malformed records give exit code 2 and a problem list, never a traceback."""
    limits_dir, coverage_path, verification_dir = make_sources(tmp_path / "src", verified_record())
    (limits_dir / "records" / "evm.json").write_text("[null, {\"standard\": []}]", encoding="utf-8")
    monkeypatch.setenv(cli.DATA_DIR_ENV, str(tmp_path / "data"))
    assert cli.main(["limits-check", "--limits-dir", str(limits_dir), "--coverage", str(coverage_path),
                     "--verification-dir", str(verification_dir)]) == 2
    error = capsys.readouterr().err
    assert "a record must be an object" in error and "Traceback" not in error


def test_table_output_shows_notes_and_other_parts() -> None:
    """get-table output ends with the notes below the table and a pointer to tables with the same number."""
    record = TableRecord("IEEE Std 802.11zz-2030", "9-7", "Values", "9.2", [12], ["11"], [["Kind"], ["A"]],
                         ["NOTE—Applies to A."], ["9-7#2"])
    text = render_table(record)
    assert text.endswith("Read it too.")
    assert "Printed right below the table:\nNOTE—Applies to A." in text
    assert "also appears as Table 9-7#2" in text
    plain = render_table(TableRecord("IEEE Std 802.11zz-2030", "9-8", "Other", "9.2", [12], ["11"], [["Kind"]], [], []))
    assert "Printed right below" not in plain and "also appears" not in plain
