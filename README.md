# ieee80211-spec

Local, read-only retrieval of IEEE 802.11 standard text, imported from PDFs you are licensed to use.
It plays the role SpecAssist plays for 3GPP: an AI agent (or you, from the command line) can list the
imported standards, browse the clause list, read a clause or a table with its page numbers, and search.

Status: Phase 2 (retrieval core and CLI). The MCP server and the limits-table export come later
(see `docs/LIMITS_JSON_SCHEMA_0_2.md` for the limits contract draft).

## Licence and data handling

- IEEE standards are copyrighted. Import only PDFs you are licensed to use, for the purposes your licence
  allows. IEEE SA restricts the use of standards content with AI systems; check your licence before using the
  index with an AI agent.
- Nothing from the standards is stored in this repository. PDFs, the index and any notes live in a **data
  folder outside the repository**; `.gitignore` only acts as a safety net.
- Text returned by queries is sent to whatever AI agent you use with this tool.

## Install

Python 3.12 (64-bit) and a virtual environment:

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install pdfplumber==0.11.11 mcp==2.3.0          # runtime
.venv\Scripts\python.exe -m pip install pytest==9.2.0 pylint==4.1.4 mypy==2.4.1  # development checks
```

The package is run from the source tree (no install step): set `PYTHONPATH=src` and call
`python -m ieee80211_spec.cli`. Below, `ieee80211-spec` stands for
`.venv\Scripts\python.exe -X utf8 -m ieee80211_spec.cli` with `$env:PYTHONPATH = "src"`.

## Data folder

Every command needs a data folder, given by `--data-dir <folder>` or the `IEEE80211_SPEC_DATA` environment
variable. The index is `<data folder>\index\ieee80211_spec.sqlite`.

```powershell
$env:IEEE80211_SPEC_DATA = "C:\path\to\ieee80211-spec-data"
```

## Commands

```powershell
ieee80211-spec import 80211-2024.pdf 80211be-2024.pdf    # (re)import; ~0.1 s per page
ieee80211-spec list-specs
ieee80211-spec toc 802.11-2024 --clause 27.3.21 --depth 5
ieee80211-spec get-clause 802.11-2024 27.3.21.4.3          # long clauses: --max-chars / --cursor
ieee80211-spec get-table 11be 36-65
ieee80211-spec search spectral mask 2.4 GHz --spec 11be      # 2-5 English keywords, all must occur
ieee80211-spec get-clause 11be B                              # an annex by its letter
```

- A standard can be named by its full designation (`"IEEE Std 802.11-2024"`) or any unique part (`11be`).
- Every answer starts with the standard, clause / table number and the PDF page plus printed page.
- Long answers end with a cursor (`get-clause --cursor`, `search --cursor`). A cursor only works for the same
  clause or search and the same index; after a re-import, repeat the request without it.
- Re-importing a standard replaces it. The new index is built in a temporary file and swapped in only when
  complete, so a failed import (unreadable PDF, no clause found, disk error) keeps the previous index.
  A lock file (`ieee80211_spec.sqlite.lock`) keeps a second import out; delete it only if no import is running.
  Close programs using the index before importing.

## How a PDF is read

- Running header and footer (standard name, copyright, licence watermark) are removed by position.
- A clause starts at a bold numbered heading ("27.3.21.1 ...", "36. ...", "B.4.1 ...", "AA.1 ..."); an annex
  starts at "Annex B" and is stored as clause "B". Table-of-contents lines are skipped.
- Tables are read as tables (not as body text) and attached to the nearest "Table x-y" title above them.
  A table split across pages is joined only when the next part opens the following page; a repeated header row
  is dropped. The same table number found elsewhere (for example in an amendment's editing instructions) is
  stored separately as "x-y#2". A table region without a title that cannot be joined this way stays in the
  clause text (in these standards mostly frame-format and timing figures); `list-specs` reports how many such
  regions a standard has.
- A split table whose first part has no bottom border is closed where its own left and right borders end, so
  its last row is not lost. Text inside a table's frame that the PDF does not assign to a cell (merged cells)
  stays searchable and does not break the join.
- Text is stored as extracted. Minus signs in the standards are en dashes (U+2013). Equations and some
  Symbol-font characters (for example Greek letters in a few table titles) do not survive the PDF text layer;
  check the page given in the answer for those.

### Known limitations

- A table's clause is the clause it is printed in. Tables float, so the clause that introduces it can differ
  (802.11-2024 Table 27-62 is printed under 27.5.8 but belongs to 27.5.2); search "Table x-y" to find the
  introducing clause before citing it.
- A split table is not joined when a page footnote sits below its first part, or when rotated header text lies
  above the detected table on the continuation page. The continuation is then stored as "x-y#2" (both parts are
  kept and searchable; read both). Found in the 2026-11-25 import: 802.11-2024 Table 33-1, 802.11be-2024
  Table 10-10.

## Checks

```powershell
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe -m pylint src tests
.venv\Scripts\python.exe -m mypy src tests
```

`tests/test_real_pdfs.py` also checks page-split tables in your own PDFs when `IEEE80211_SPEC_PDF_DIR` points
to the folder holding `80211-2024.pdf` and `80211be-2024.pdf`; otherwise it is skipped.
