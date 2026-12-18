# ieee80211-spec

Local, read-only retrieval of IEEE 802.11 standard text, imported from PDFs you are licensed to use.
It plays the role SpecAssist plays for 3GPP: an AI agent (or you, from the command line) can list the
imported standards, browse the clause list, read a clause or a table with its page numbers, and search.

Status: retrieval core, CLI and MCP server (Phase 4: the server is being tried with Claude Code and Codex).
The limits dataset follows `docs/LIMITS_JSON_SCHEMA_0_2.md`.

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
ieee80211-spec search spectral mask 2.4 GHz --spec 11be      # 2-5 keywords, every word must occur
ieee80211-spec search EVM 限制 --spec 11be                    # known terms also in the standard's wording (Table 36-65)
ieee80211-spec search 頻譜遮罩 --strict                        # only the words as typed (no expansion)
ieee80211-spec get-clause 11be B                              # an annex by its letter
```

- A standard can be named by its full designation (`"IEEE Std 802.11-2024"`) or any unique part (`11be`).
- Every answer starts with the standard, clause / table number and the PDF page plus printed page.
- Long answers end with a cursor (`get-clause --cursor`, `search --cursor`). A cursor only works for the same
  clause or search and the same index; after a re-import, repeat the request without it.
- Search terms (Chinese and abbreviations): `search` (and MCP `search_spec`, unless `expand` is false) also searches
  the known terms of `src/ieee80211_spec/search_terms.json` in the standard's wording, and lists what it searched at
  the top of the answer. Each known term needs one of its wordings to occur; every other word must occur as typed.
  For example `EVM 限制` / `EVM限制` / `誤差向量幅度上限` -> transmitter / relative constellation error;
  `接收靈敏度` / `最低靈敏度` / `RX sensitivity` -> receiver minimum input (level) sensitivity; `頻譜遮罩` / `SEM` -> transmit
  spectral mask; `中心頻率誤差` / `頻率容差` -> transmit center frequency tolerance; `CFO` -> carrier frequency offset
  (`residual CFO` stays residual CFO; CFO is not mapped to the frequency tolerance). The term as typed stays one of
  the choices, so the expanded search finds everything the strict one does. Every other word, Chinese included, must
  still occur as typed: name the standard with `--spec 11be`, not by typing "11be" into the query. `--strict` (MCP
  `expand` false) searches only the words as typed; a query without a known term gives the same answer and cursor
  either way. To add a term, edit the JSON (UTF-8): `aliases` are what users type (letters match whole words in any
  case; Chinese also inside longer Chinese text; spaces next to Chinese are optional), `search` the standard's
  phrases. Keep aliases narrow (no single generic word such as 限制). An invalid file stops expanded searches with the
  place of the problem; strict searches keep working. The file is read again when it changes and is built into the
  exe (make_bundle.ps1).
- Loose candidates after No match: when an expanded search (no `--strict`, MCP `expand` true) finds nothing on its
  first page, the unchanged "No match" text is followed by a separate "Loose candidates (not evidence)" section of at
  most min(limit, 5) clauses or tables, numbered C1, C2, ... and without a cursor. Each says what found it ("has:
  ...; not required: ..." or a vector score). They may ignore conditions of the question: read each with
  `get-clause` / `get-table` before answering. Word candidates come first (`src/ieee80211_spec/candidates.py`):
  common Chinese words become the standard's English wording (前導碼 -> preamble, 打洞 -> punctured, 頻寬 ->
  bandwidth, ...), a standard named in the query (`11be`, `802.11be-2024`) becomes the spec filter when `--spec` is
  not given and it names exactly one imported standard (`11b` / `11ax` mean the base standard, `11be` the
  amendment; a standard not imported, such as `11bn` today, is reported and no other one stands in: when none of
  the standards a query names is imported, no candidates are given, by words or vectors; `11Mbps`, `11ms`,
  `11dB` stay words), and Chinese text with no known wording is listed as not searched. Then numbers, single letters and
  general words are left out, and for a query with Chinese text one more condition (at most 6 such searches, run
  only while candidates are missing, and at most two such candidates);
  numbers or letters are never searched alone, and an English-only query keeps every word. Short topics follow: two
  adjacent words with English wording searched as one phrase, also with a few general variants (configuration <->
  setting, changed -> change; at most 6 phrase searches, the best hit of each). Vector candidates are searched only
  after No match and when they are set up (next item). The word, topic and vector lists are fused by reciprocal rank
  without repeats (a clause found several ways ranks first).
- Short-topic candidates after hits: a long query (at least 3 strong words) whose exact hits are all special cases
  (for example procedures that hold every word) also gets the section, with only short-topic candidates not already
  on the page, so the general rule titled with the short topic can be read; no vectors run then. Hits of an exact
  search are never changed, `--strict` / `expand` false and later pages give no candidates, and the Python API
  `SpecIndex.search` stays strict by default.
- Vector candidates (optional; the default exe and plugin zips leave them out, see "Vector plugins" below for the
  local vector builds): install the extra (`pip install ".[vectors]"`: numpy, onnxruntime, tokenizers) and set
  `IEEE80211_SPEC_VECTOR_DIR` (or start the MCP server with `--vector-dir <absolute path>`) to a vector folder
  holding `model\model.onnx` and `model\tokenizer.json` (multilingual-e5-small ONNX, provided by you; nothing is
  downloaded) and `bench\vectors_full.npy` / `.json` (vectors with doc_id, kind and ref only, no standard text). Keep
  the folder outside the repository. The vectors are loaded on the first search that needs them (a few seconds,
  about 0.5 GB of memory), kept for later searches and loaded again when a vector file, the model or the index
  changes. They are refused, with the reason in the candidate section, when they were built from another index (SHA-256,
  rows per standard and the clause / table order), another model or tokenizer, or are damaged (vectors built here
  also record their file's SHA-256; a build replaces the metadata last, after removing the old one); a missing package or file is reported the same
  way. Word candidates and all other tools keep working. After every import, for every imported standard (an
  amendment such as 11bn included), rebuild them (about 35 minutes for 802.11-2024 plus 802.11be-2024 on 4 CPU
  threads) and check them:

  ```powershell
  python -m ieee80211_spec.vectors build --data-dir <data folder> --vector-dir <vector folder>
  python -m ieee80211_spec.vectors check --data-dir <data folder> --vector-dir <vector folder>
  ```

- Vector plugins (this PC only): `make_bundle.ps1 -Plugin -Client claude-team|codex|cursor -DataDir <local folder>
  -VectorDir <local folder> [-BuildPython <python with .[vectors] and PyInstaller>]` builds a `-vectors` zip whose
  server reads the index in `-DataDir` in place (`--data-dir`, no `--index-from` copy) and gets `--vector-dir`; its exe
  holds numpy, onnxruntime and tokenizers, never the model, the vectors or the index. Both paths must be absolute
  paths on a local drive and are built into the zip, so it works only on this PC (or one with the same folders); do
  not hand it out. The vectors are checked against the index before the build (it stops if they do not fit), and
  must be rebuilt after every re-import, or every search falls back to word candidates with a note. Each AI tool's
  server loads the vectors separately (about 0.5 GB each). Without `-VectorDir` every build is as before.
- `toc` prints the whole list unless `--max-entries N` or `--cursor` is given; then it prints one page (default
  250 clauses, kept to about 20,000 characters by an estimate; a page holds at least one clause) ending with a cursor. The pages joined without their cursor lines
  equal the whole list.
- Re-importing a standard replaces it. The new index is built in a temporary file and swapped in only when
  complete, so a failed import (unreadable PDF, no clause found, disk error) keeps the previous index.
  A lock file (`ieee80211_spec.sqlite.lock`) keeps a second import out; delete it only if no import is running.
  Close programs using the index before importing.

## MCP server

`python -m ieee80211_spec.server` serves the index over MCP (stdio) with five read-only tools: `list_specs`,
`get_toc`, `get_clause`, `get_table` and `search_spec`. They return the same text as the CLI commands
(`get_toc` always pages, like `toc --max-entries 250`; `get_clause` takes `max_chars` 200-20,000). Every call opens
the index anew, so a re-import is used by the next call; close the server if an import reports the index is in use.
The server sends answering rules to the agent as its instructions (versions, search wording, separating quoted text
from calculations, "no match" is not "not in the standard"); see `AGENT_RULES` in `src/ieee80211_spec/server.py`.

Tool errors say what is wrong and how to fix it without quoting the argument values (invalid arguments are reported
by field name and rule), and the server only logs warnings,
so neither tool arguments nor standard text reach its log. Tables are returned whole (the largest in 802.11-2024 is
about 28,000 characters).

Give the client absolute paths and the data folder. Claude Code:

```powershell
claude mcp add ieee80211-spec -e PYTHONPATH=C:\path\to\mcp\ieee\src `
  -e IEEE80211_SPEC_DATA=C:\path\to\ieee80211-spec-data `
  -- C:\path\to\mcp\ieee\.venv\Scripts\python.exe -X utf8 -m ieee80211_spec.server
```

Codex (`~/.codex/config.toml`):

```toml
[mcp_servers.ieee80211-spec]
command = 'C:\path\to\mcp\ieee\.venv\Scripts\python.exe'
args = ["-X", "utf8", "-m", "ieee80211_spec.server"]
env = { PYTHONPATH = 'C:\path\to\mcp\ieee\src', IEEE80211_SPEC_DATA = 'C:\path\to\ieee80211-spec-data' }
```

## One-step setup and sharing inside the company

`setup.ps1` installs everything on one PC: `.venv`, the index (copied with `-IndexFrom <folder>` or imported with
`-Pdf <files>`; default data folder `%LOCALAPPDATA%\ieee80211-spec-data`) and the MCP entry for Claude Code and / or
Codex (`-Client claude|codex|both|none`). Re-running it is safe.

To share without running a server, the maintainer:

1. runs `make_bundle.ps1 -PublishIndex \\server\share\ieee-index -DataDir <data folder>`: it writes
   `dist\ieee80211-spec-<date>-<commit>.zip` (code, docs and the package wheels for offline installation; no index,
   no IEEE text) and copies the index to the shared folder, whose access must be limited to people the IEEE licence
   covers;
2. gives colleagues the zip, the share path and `docs/QUICKSTART_zh.md`; each runs
   `setup.ps1 -IndexFrom \\server\share\ieee-index -Wheelhouse .\wheels`.

After a re-import, follow [Updating the index](#updating-the-index).

`make_bundle.ps1 -Exe` builds Windows programs with PyInstaller instead (`...-exe.zip`; the server folder is about
47 MB unpacked, and the zip is 54 MB with `-WithCli`, which adds `ieee80211-spec.exe` for importing PDFs). Colleagues then need no Python:
`setup.ps1 -IndexFrom ...` registers `ieee80211-spec-mcp\ieee80211-spec-mcp.exe` directly, and
`ieee80211-spec-mcp.exe --check` lists the imported standards. The programs are unsigned: company antivirus may
block them until IT allows or signs them, and their first start after unpacking can take 10-20 s while they are
scanned (setup.ps1 gives Codex a 60 s start-up limit).

`make_bundle.ps1 -Plugin` builds a Claude Code marketplace instead (`...-plugin.zip`, from `plugin/claude/` plus the
server exe inside the plugin; the plugin version is the build time to the second, so `claude plugin update` sees
each build as new). The plugin declares the MCP server, a skill with the working order, and an `index_folder` setting
for the shared index folder. A SessionStart hook runs `ieee80211-spec-mcp.exe --sync-index <folder> --data-dir
${CLAUDE_PLUGIN_DATA}`:
- it copies `ieee80211_spec.sqlite` when its size or modification time changed, so publish a new index with
  `make_bundle.ps1 -PublishIndex` (a re-import always changes the file's time);
- one session at a time copies (an operating-system lock on `ieee80211_spec.sqlite.sync.lock`, released when the
  process ends, so a killed session never blocks the next; a session that finds it held keeps the local index), and
  a copy replaces the local index only when the shared file did not change meanwhile and the copy passes the checks:
  schema version, tables, index version, `PRAGMA quick_check`, and every standard's clauses and tables present (the
  local index gets the same checks without `quick_check` at each start);
- when the share cannot be reached, a readable local index is used; problems go to stderr with exit code 2, which
  Claude Code shows to the user, while the one-line messages on stdout reach the model and so carry no paths.

Claude Code runs a plugin from a local-folder marketplace in place, so colleagues unpack the zip on their own disk,
not on a share (steps in `docs/QUICKSTART_zh.md`).

`make_bundle.ps1 -Plugin [-Client codex|cursor|antigravity] -WithIndex -DataDir <data folder>` builds any of these
plugins with the index inside (`...-index.zip`): the index must pass the same checks as a new copy (with
`quick_check`), in the data folder and again once copied into the plugin, it is placed at
`<plugin>\index\ieee80211_spec.sqlite`, and the server runs as
`ieee80211-spec-mcp.exe --bundled-index`, which serves the index next to the program's own folder (opened read-only),
so the setting is the same in every AI tool whatever variables or working folder it gives the server; it stops at
once (code 2) when that index is missing. The Claude Code plugin then has no index copy hook and no `index_folder`
setting (it keeps the session-context hook, see below). No
shared folder is needed, but the zip itself holds IEEE text (give it only to people covered by the licence), and a
new index means a new zip. The zip also holds `INSTALL_SOP_zh.md` (from `docs/`), the step-by-step installation for
colleagues.

`make_bundle.ps1 -Plugin -Client codex|cursor|antigravity -IndexFrom <shared folder>` builds the plugin for Codex
(a marketplace, `plugin/codex/`), Cursor (`plugin/cursor/`) or Antigravity CLI (`plugin/antigravity/`, with the
skill body also as `rules/AGENTS.md`), each with the same skill. These tools have no per-user plugin setting, so the
shared folder is built in and the server runs as `ieee80211-spec-mcp.exe --index-from <folder>`: it answers at once
and copies, with the same checks and lock, in a background thread into `%LOCALAPPDATA%\ieee80211-spec-sync` (one copy
for all three tools; `IEEE80211_SPEC_DATA` is not used). Every tool call opens the local index anew and checks it as
a new copy is checked (without `quick_check`). Until a usable copy is there, the tools say the index is being copied
and not to answer from memory; when this session's update failed or could not be confirmed, every answer carries a
note for the user. A copy made from another shared folder, or a usable one without a record of its folder, is not
replaced; the error says how to switch (the record keeps the folder even while an update is under way). Cursor also
starts installed Claude Code plugins, without filling in `${CLAUDE_PLUGIN_DATA}`; the shared-folder Claude Code plugin
then exits at once (code 2), so only the Cursor plugin's tools are offered there. A Claude Code plugin built with
-WithIndex does not use that variable, so Cursor may offer its tools as well, each set serving its own plugin's index.

`make_bundle.ps1 -Plugin -Client oep -DataDir <data folder>` builds the Claude Code plugin for OEP on this PC
(`...-oep.zip`): the plugin itself at the zip root (`.claude-plugin/plugin.json`, the server exe and the skill), as
OEP installs one plugin per zip, without the SessionStart hook (OEP runs no hooks) and the `index_folder` setting.
OEP refuses a plugin larger than 64 MiB unpacked, so the index stays out of the zip: the index in the data folder
must pass the same checks as for -WithIndex (with `quick_check`), and the server runs as
`ieee80211-spec-mcp.exe --data-dir <data folder>` (the full path, built in), reading that index in place, so a
re-import there is used without a new zip, while moving the data folder needs one. Not with -WithIndex or -IndexFrom.

`make_bundle.ps1 -Plugin -Client claude-team -DataDir <data folder>` builds the team Claude Code marketplace
(`...-claude-team.zip`, installed as `docs/OEP_TEAM_INSTALL_zh.md` describes): the server reads the data folder in
place as the OEP plugin does, without the index copy hook and the `index_folder` setting, but with the session-context
hook. Not with -WithIndex or -IndexFrom.

Every Claude Code plugin (`claude`, `claude-team`, with or without -WithIndex) has a SessionStart hook that runs
`ieee80211-spec-mcp.exe --session-context` (exec form, no shell; the exe answers it without loading the MCP library).
It prints a fixed hint (`SESSION_CONTEXT` in `src/ieee80211_spec/session_context.py`) as the hook's
`additionalContext`: questions on what an IEEE 802.11 standard defines
or requires go to the skill and tools first, also without naming the plugin, and other questions are unaffected.
Claude Code has no declarative way for a plugin to add context to every session (a plugin `CLAUDE.md` is not
loaded; a skill loads only when its description matches), so colleagues need no `CLAUDE.md` rule. The hook reads no
input, writes nothing and grants no permission: tool calls still go through the user's permission settings. OEP runs
no hooks; the Codex, Cursor and Antigravity plugins rely on their skill or rules as before.

## Updating the index

After a corrected or new standard, or a code change in how PDFs are read, the maintainer:

1. Re-imports into the data folder the zips and the shared index are made from (`-DataDir`), closing first any
   program that reads that folder directly (an import that finds the index in use says so and changes nothing):

   ```powershell
   ieee80211-spec --data-dir <data folder> import <PDF folder>\80211-2024.pdf <PDF folder>\80211be-2024.pdf
   ieee80211-spec --data-dir <data folder> list-specs
   ```

   An import replaces only the standards it is given; the others stay. A failed import keeps the previous index.
   When the index format changed (`SCHEMA_VERSION` in `src/ieee80211_spec/store.py`), the import refuses the old
   index: delete `<data folder>\index\ieee80211_spec.sqlite` and import every PDF again.
2. Checks the new index with `IEEE80211_SPEC_DATA` and `IEEE80211_SPEC_PDF_DIR` set (see [Checks](#checks)) and
   `pytest -q -rs`, which lists every skipped test with its reason:
   - same PDFs, new import code: with both variables set no test is skipped today; a skipped retrieval test means the
     fixed questions did not run, so a passing run has not checked the index.
   - a corrected or new edition of a standard the questions cover: every retrieval question is skipped ("does not
     hold the golden files"), because `tests/golden/retrieval_set.json` records each PDF's SHA-256. Check the
     expected answers against the new PDF's pages and update the questions as `docs/RETRIEVAL_GOLDEN_SET.md`
     describes; replacing only the hashes, or a run that passes with the questions skipped, does not check the new
     file. A newly added standard has no questions until some are written.
3. Own tools: a Claude Code plugin whose `index_folder` is `<data folder>\index` copies the new index at its next
   session start; a server reading the data folder directly (`setup.ps1`, `IEEE80211_SPEC_DATA`) uses it at its next
   call; an `-index` plugin you installed keeps its own index until you install the rebuilt zip (step 4).
4. Colleagues, by what they installed:
   - `-index` plugins: rebuild all four and send the new zips; colleagues update as `docs/QUICKSTART_zh.md` (更新)
     says. The zip name holds the date and commit, so a rebuild on the same day from the same commit overwrites the
     previous zip.

     ```powershell
     foreach ($client in "claude", "codex", "cursor", "antigravity") {
         powershell -ExecutionPolicy Bypass -File make_bundle.ps1 -Plugin -Client $client -WithIndex -DataDir <data folder>
     }
     ```

   - shared-folder plugins and `setup.ps1` installs: `make_bundle.ps1 -PublishIndex <shared folder> -DataDir <data
     folder>`; the plugins copy the new index at their next start, and `setup.ps1` users run `setup.ps1` again. This
     command first builds the default setup zip, downloading the wheels (internet access needed), and only then
     copies the index; add `-Exe` or `-Plugin ...` to build that zip instead.
5. After an index format change, servers built before it refuse the new index ("built by another version";
   shared-folder plugins keep their previous copy and say so): rebuild and send every zip colleagues use, and update
   your own plugin too. `-index` zips carry their own program and index, so step 4 already covers them.

## How a PDF is read

- Running header and footer (standard name, copyright, licence watermark) are removed by position.
- A clause starts at a bold numbered heading ("27.3.21.1 ...", "36. ...", "B.4.1 ...", "AA.1 ..."); an annex
  starts at "Annex B" and is stored as clause "B". Headings are 10-12 pt upright Arial, so small bold labels
  inside figures ("1. Successful ..."), bold Times definition terms ("2.16 GHz mask PPDU: ...") and an amendment's
  bold italic instructions stay body text; a heading wrapped onto a second line keeps its full title, and the
  second line of a wrapped table title or figure caption stays with it. Subclauses an amendment inserts with a
  letter suffix ("4.3.16a") are clauses of their own.
  Table-of-contents lines are skipped.
- A heading that repeats a number with "(continued)" continues that clause. Where the standard itself numbers two
  subclauses alike (802.11-2024 has two 8.3.5.17 and two 9.6.7.20), the later one is stored as "8.3.5.17#2";
  `get-clause` names the other one; `toc --clause 8.3.5.17` lists both occurrences, each with its own subclauses,
  and `toc --clause 8.3.5.17#2` lists only that occurrence and its subclauses.
- Tables are read as tables (not as body text) and attached to the nearest "Table x-y" title above them
  (annex tables: "Table E-1"). A table split across pages is joined only when the next part opens the following
  page; a repeated header row is dropped, and a page footnote below the first part does not stop the join.
  The same table number found elsewhere (for example in an amendment's editing instructions) is stored
  separately as "x-y#2"; `get-table` names the other parts with the same number. A table region without a title
  that cannot be joined this way stays in the clause text with its empty cells kept ("7 |  | x"), so values keep
  their columns (in these standards mostly frame-format and timing figures); `list-specs` reports how many such
  regions a standard has.
- NOTE lines and lettered table footnotes ("^(a) ...") printed right below a table (small type, same page) are
  shown with the table by `get-table` and also stay in the clause text.
- A split table whose first part has no bottom border is closed where its own left and right borders end, so
  its last row is not lost. Text inside a table's frame that the PDF does not assign to a cell (merged cells)
  stays searchable and does not break the join.
- Figures are drawings: only the text labels inside them are extracted (as clause text above the caption).
  Each caption is preceded by a line "[Figure x-y on PDF page N: the drawing is not extracted ...]"; read that
  page for curves, levels and arrows.
- An amendment's change marks are kept: struck-through (deleted) text appears as `[-old-]` and underlined
  (inserted) text as `[+new+]`, for example `[-137-][+138+]`. Read the editing instruction above the text
  ("Change ... as follows") to know what the marks apply to. Only thin black filled rules count: blue
  hyperlink underlines, white masks and the line drawings of
  figures and equations do not. In a base standard the same marks only show text printed underlined or struck
  through (802.11-2024 has a handful, for example a struck-out "is" in 9.6.24.9), not a change. Underlines drawn
  as stroked lines are not shown either (a few figure labels in the base standard, for example 802.11-2024 p2514).
  Text that the PDF itself writes with brackets ("PPDU[+SigExt]", "[+1, –1]") is kept as printed.
- Superscripts are kept apart as `^(...)`: an exponent (Table 16-4 "2^(12) – 1 octets"), a footnote reference
  ("Table 10-10.^(9)") and a footnote letter ("16^(a)" in Table E-1 is operating class 16 with footnote a; the
  footnote itself starts with "^(a)"). Subscripts stay as plain text after their base (N_SS reads "N SS").
  The same notation marks exponents and footnote letters: "1/2^(a)" in Table 20-10 is the code rate 1/2 with
  footnote a, so check the table's footnotes before reading a cell as a power. Inside equations a superscript set
  in several fonts can come out in pieces ("x^(()j)"), a superscript wrapped onto the next line is closed at the
  line end, and fraction and equation lines (already interleaved by the PDF text layer) can carry many "^("
  marks with unbalanced parentheses; read the PDF page for equations.
- Text is stored as extracted. Minus signs in the standards are en dashes (U+2013). Equations and some
  Symbol-font characters (for example Greek letters in a few table titles) do not survive the PDF text layer;
  check the page given in the answer for those.

### Known limitations

- A table's clause is the clause it is printed in. Tables float, so the clause that introduces it can differ
  (802.11-2024 Table 27-62 is printed under 27.5.8 but belongs to 27.5.2); search "Table x-y" to find the
  introducing clause before citing it.
- A split table is not joined when text outside its detected frame lies between the parts. 802.11-2024
  Table 33-1 is wider than the page: its outer columns are cut off at the page edges in the PDF itself, so
  their text lies outside the table and the second part is stored as "33-1#2" (`get-table` points to it; read
  both, and the PDF page for the cut-off columns).
- Figures are not extracted. The text just before a "[Figure ...]" marker may hold labels from the drawing, also from
  an unrelated drawing on the same page. Spectral mask figures are examples not drawn to scale and their clauses
  state the mask levels and breakpoints, so the answering guide (SKILL.md and the server's rules) has the agent
  redraw a mask from the text in the shape its clause states, labelled as not the IEEE figure; where the text leaves
  part of the shape to a figure (EHT preamble puncturing), and for all other figures, read the PDF page.
- The pages before clause 1 (title page, abstract, introduction) are not indexed. For an amendment, the
  standard it amends is stated on its title page.
- `search` lists only clauses and tables that contain every word. No match does not show that the standard
  lacks the topic: try fewer or other words, in the standard's own terms (it writes "transmitter constellation
  error", rarely "EVM"; "punctured", not "preamble puncturing"). Chinese words match only as the known terms of
  `search_terms.json` (see Commands); other Chinese words never match. Type units as printed ("µs", not "us").
  Loose candidates (see Commands) are leads only: they can miss the right clause or ignore a
  condition such as the PHY, bandwidth or MCS.

## Checks

```powershell
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe -m pylint src tests
.venv\Scripts\python.exe -m mypy src tests
```

`tests/test_real_pdfs.py` also checks page-split tables in your own PDFs when `IEEE80211_SPEC_PDF_DIR` points
to the folder holding `80211-2024.pdf` and `80211be-2024.pdf`; otherwise it is skipped.
`tests/test_golden_retrieval.py` runs the fixed retrieval questions (`tests/golden/retrieval_set.json`, see
`docs/RETRIEVAL_GOLDEN_SET.md`) against your index when `IEEE80211_SPEC_DATA` points to a data folder whose index
holds the same PDFs; otherwise only the file format is checked. After changing how PDFs are read or imported,
re-import with the current code first: the questions compare file hashes, not the code that built the index.
`tests/test_vectors.py` builds, checks and searches small vector files (with a stand-in for the model) only where
numpy is installed (`.[vectors]`); without it those tests are skipped and the rest use stand-ins.
