"""Fixed retrieval questions (tests/golden/retrieval_set.json) checked against the user's own index.

The file format is checked always. The questions run only when IEEE80211_SPEC_DATA points to a data folder whose
index holds the documents listed in the file with the same SHA-256; otherwise they are skipped. Each question
records separately what a Chinese query typed directly into the CLI returns (cli_zh) and what the English keyword
searches an agent sends return (agent_en); lookups check pages, structure, numbers, short condition fragments and
hashes of longer excerpts. Both are recorded for the strict search (SpecIndex.search() default); the searches with
known terms expanded (the CLI and MCP default) are checked separately: every expected English hit stays in the first
five, and the Chinese names of known terms find their clause or table. Format and rules: docs/RETRIEVAL_GOLDEN_SET.md.
"""
from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from ieee80211_spec.paths import DATA_DIR_ENV, INDEX_FILE
from ieee80211_spec.store import ClauseRecord, SpecIndex, TableRecord

GOLDEN_FILE = Path(__file__).parent / "golden" / "retrieval_set.json"
GOLDEN: dict[str, Any] = json.loads(GOLDEN_FILE.read_text(encoding="utf-8"))
TOP = 5
MAX_EXPECTED_TEXT = 40
SHA256_HEX = re.compile(r"[0-9a-f]{64}")
ROOT_FIELDS: dict[str, Any] = {"format": str, "about": str, "documents": dict, "questions": list}
QUESTION_FIELDS: dict[str, Any] = {"id": str, "seed": str, "covers": list, "question": str, "cli_zh": dict,
                                   "agent_en": list, "lookups": list}
SEARCH_FIELDS: dict[str, Any] = {"origin": str, "spec": str, "query": str, "expect": (str, list), "absent": list,
                                 "note": str}
ORIGINS = {"round29", "added"}
LOOKUP_FIELDS: dict[str, dict[str, Any]] = {
    "get_clause": {"get_clause": str, "spec": str, "note": str, "pdf_pages": list, "printed_pages": list, "level": int,
                   "other_occurrences": list, "body_contains": list, "body_excerpt": dict},
    "get_table": {"get_table": str, "spec": str, "note": str, "pdf_pages": list, "printed_pages": list,
                  "other_occurrences": list, "rows_include": list, "rows_exclude": list, "row_count": int,
                  "notes_count": int, "cells_contain": list, "notes_contain": list},
    "toc": {"toc": str, "spec": str, "note": str, "depth": int, "include": list, "exclude": list, "first": str,
            "first_pdf_page": int},
}
EXCERPT_FIELDS: dict[str, Any] = {"from": str, "length": int, "sha256": str}
# List fields: what each item must be, and whether an empty list is a meaningful expectation.
LIST_ITEMS: dict[str, tuple[str, bool]] = {
    "covers": ("text", False), "pdf_pages": ("page", False), "printed_pages": ("text", False),
    "other_occurrences": ("text", True), "body_contains": ("text", False), "cells_contain": ("text", False),
    "notes_contain": ("text", False), "rows_include": ("row", False), "rows_exclude": ("row", False),
    "include": ("text", False), "exclude": ("text", False), "absent": ("ref", False),
}
NOT_CHECKS = {"get_clause", "get_table", "toc", "spec", "note", "depth"}
CONTENT_KEYS = ("body_contains", "cells_contain", "notes_contain")


def has_type(value: Any, expected: Any) -> bool:
    """Tell whether a value has the expected JSON type (a boolean is not a number).

    Args:
        value: Value from the golden file.
        expected: A type or a tuple of types.

    Returns:
        True when the type matches.
    """
    if expected is int:
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, expected)


def item_ok(value: Any, kind: str) -> bool:
    """Tell whether one list item is valid.

    Args:
        value: The item.
        kind: "text" (string with a visible character), "page" (positive number), "ref" ("clause x" /
            "table y") or "row" (non-empty list of strings; a cell may be "" for a blank cell).

    Returns:
        True when the item is valid.
    """
    if kind == "page":
        return has_type(value, int) and value > 0
    if kind == "row":
        return isinstance(value, list) and bool(value) and all(isinstance(cell, str) for cell in value)
    if kind == "ref":
        return isinstance(value, str) and re.fullmatch(r"(clause|table) \S+", value) is not None
    return isinstance(value, str) and bool(value.strip())


def field_problems(where: str, item: Any, fields: dict[str, Any], required: set[str]) -> list[str]:
    """Check one object against its closed field list, the field types and the list items.

    Args:
        where: Label used in the messages.
        item: Object from the golden file.
        fields: Allowed keys and their types.
        required: Keys that must be present.

    Returns:
        Messages for an object of the wrong type, unknown, missing or wrongly typed keys and bad list items.
    """
    if not isinstance(item, dict):
        return [f"{where}: must be an object"]
    problems = [f"{where}: unknown key {key}" for key in sorted(set(item) - set(fields))]
    problems += [f"{where}: missing {key}" for key in sorted(required - set(item))]
    for key, value in item.items():
        if key not in fields:
            continue
        if not has_type(value, fields[key]):
            problems.append(f"{where}: {key} has the wrong type")
        elif key in LIST_ITEMS:
            kind, empty_allowed = LIST_ITEMS[key]
            if not value and not empty_allowed:
                problems.append(f"{where}: {key} must not be empty")
            if not all(item_ok(element, kind) for element in value):
                problems.append(f"{where}: {key} has an invalid item")
    return problems


def golden_problems(golden: Any) -> list[str]:
    """List what is wrong with a golden file (closed keys, types, real checks, no long standard text).

    Args:
        golden: Parsed golden file.

    Returns:
        One message per problem; empty when the file is well formed.
    """
    problems = field_problems("file", golden, ROOT_FIELDS, set(ROOT_FIELDS))
    if problems[:1] == ["file: must be an object"]:
        return problems
    documents = golden.get("documents")
    if isinstance(documents, dict):
        if not documents:
            problems.append("documents must list at least one standard")
        problems += [f"documents: {doc_id} needs a 64-hex SHA-256" for doc_id, sha256 in documents.items()
                     if not isinstance(sha256, str) or not SHA256_HEX.fullmatch(sha256)]
    questions = golden.get("questions")
    if isinstance(questions, list):
        if not questions:
            problems.append("questions must not be empty")
        ids = [question.get("id") for question in questions if isinstance(question, dict)]
        problems += [f"duplicate question id {qid}" for qid in sorted({str(qid) for qid in ids if ids.count(qid) > 1})]
        for question in questions:
            problems += question_problems(question)
    return problems


def question_problems(question: Any) -> list[str]:
    """Check one question with its searches and lookups.

    Args:
        question: One question of the golden file.

    Returns:
        Messages for every problem found.
    """
    qid = str(question.get("id", "?")) if isinstance(question, dict) else "?"
    problems = field_problems(qid, question, QUESTION_FIELDS, set(QUESTION_FIELDS) - {"cli_zh"})
    if not isinstance(question, dict):
        return problems
    searches = [("cli_zh", question["cli_zh"])] if "cli_zh" in question else []
    agent_en = question.get("agent_en")
    searches += [("agent_en", search) for search in (agent_en if isinstance(agent_en, list) else [])]
    lookups = question.get("lookups")
    lookups = lookups if isinstance(lookups, list) else []
    if not searches and not lookups:
        problems.append(f"{qid}: no search and no lookup")
    for kind, search in searches:
        problems += search_problems(f"{qid} {kind}", search, kind == "agent_en")
    for lookup in lookups:
        problems += lookup_problems(qid, lookup)
    return problems


def search_problems(where: str, search: Any, agent: bool) -> list[str]:
    """Check one search: closed keys, origin for agent searches, and an expectation that checks something.

    Args:
        where: Label used in the messages.
        search: One cli_zh or agent_en search.
        agent: True for an agent_en search (origin required).

    Returns:
        Messages for every problem found.
    """
    fields = SEARCH_FIELDS if agent else {key: value for key, value in SEARCH_FIELDS.items() if key != "origin"}
    required = {"spec", "query", "expect"} | ({"origin"} if agent else set())
    problems = field_problems(where, search, fields, required)
    if not isinstance(search, dict):
        return problems
    origin = search.get("origin")
    if agent and not (isinstance(origin, str) and origin in ORIGINS):
        problems.append(f"{where}: origin must be one of {sorted(ORIGINS)}")
    expect = search.get("expect")
    if expect != "no_match" and not (isinstance(expect, list) and all(item_ok(ref, "ref") for ref in expect)):
        problems.append(f"{where}: expect must be no_match or a list of clause / table references")
    if expect == [] and not search.get("absent"):
        problems.append(f"{where}: an empty expect needs absent, or the search checks nothing")
    return problems


def lookup_problems(qid: str, lookup: Any) -> list[str]:
    """Check one lookup: closed keys, types, at least one check, paired keys and short expected text.

    Args:
        qid: Question id for the messages.
        lookup: One lookup of the golden file.

    Returns:
        Messages for every problem found.
    """
    kinds = [kind for kind in LOOKUP_FIELDS if isinstance(lookup, dict) and kind in lookup]
    if len(kinds) != 1:
        return [f"{qid}: a lookup needs exactly one of {sorted(LOOKUP_FIELDS)}"]
    where = f"{qid} {kinds[0]} {lookup[kinds[0]]}"
    problems = field_problems(where, lookup, LOOKUP_FIELDS[kinds[0]], {kinds[0], "spec"})
    if not set(lookup) - NOT_CHECKS:
        problems.append(f"{where}: no check")
    if ("first" in lookup) != ("first_pdf_page" in lookup):
        problems.append(f"{where}: first and first_pdf_page go together")
    excerpt = lookup.get("body_excerpt")
    if isinstance(excerpt, dict):
        problems += field_problems(f"{where} body_excerpt", excerpt, EXCERPT_FIELDS, set(EXCERPT_FIELDS))
        if not (has_type(excerpt.get("length"), int) and excerpt["length"] > 0 and item_ok(excerpt.get("from"), "text")
                and isinstance(excerpt.get("sha256"), str) and SHA256_HEX.fullmatch(excerpt["sha256"])):
            problems.append(f"{where}: body_excerpt needs a start fragment, a positive length and a 64-hex SHA-256")
    long_texts = [text for text in expected_texts(lookup) if len(text) > MAX_EXPECTED_TEXT]
    if long_texts:
        problems.append(f"{where}: expected text must be short fragments, not standard text: {long_texts}")
    return problems


def expected_texts(lookup: dict[str, Any]) -> list[str]:
    """Collect the expected strings of a lookup that come from the standard (cells, fragments, excerpt start).

    Args:
        lookup: One lookup of the golden file (items of the wrong type are skipped; field_problems reports them).

    Returns:
        Every expected cell and fragment.
    """
    texts: list[str] = []
    for key in ("rows_include", "rows_exclude", *CONTENT_KEYS):
        value = lookup.get(key)
        items = value if isinstance(value, list) else []
        for item in items:
            texts += [cell for cell in item if isinstance(cell, str)] if isinstance(item, list) else []
            texts += [item] if isinstance(item, str) else []
    excerpt = lookup.get("body_excerpt")
    if isinstance(excerpt, dict) and isinstance(excerpt.get("from"), str):
        texts.append(excerpt["from"])
    return texts


def squeeze(text: str) -> str:
    """Collapse runs of white space (line breaks of the PDF) into single spaces.

    Args:
        text: Text to normalise.

    Returns:
        The text with single spaces.
    """
    return " ".join(text.split())


def compare_hits(found: list[str], search: dict[str, Any]) -> None:
    """Compare the first TOP hits of a search with its expectation.

    Args:
        found: Hits as "clause x" / "table y", best first.
        search: Search of the golden file (expect, optional absent).
    """
    if search["expect"] == "no_match":
        assert not found, f"expected no match, got {found}"
    else:
        missing = [ref for ref in search["expect"] if ref not in found]
        assert not missing, f"not in the first {TOP} hits: {missing}; got {found}"
    present = [ref for ref in search.get("absent", []) if ref in found]
    assert not present, f"recorded as a miss but now found: {present}; update the golden file"


def compare_pages(record: ClauseRecord | TableRecord, lookup: dict[str, Any]) -> None:
    """Compare the pages and other occurrences of a clause or table with the expectation.

    Args:
        record: Clause or table read from the index.
        lookup: Lookup of the golden file.
    """
    assert record.pdf_pages == lookup.get("pdf_pages", record.pdf_pages)
    assert record.printed_pages == lookup.get("printed_pages", record.printed_pages)
    assert list(record.other_occurrences) == lookup.get("other_occurrences", list(record.other_occurrences))


def compare_clause(record: ClauseRecord, lookup: dict[str, Any]) -> None:
    """Compare a clause with a get_clause lookup.

    Args:
        record: Clause read from the index.
        lookup: get_clause lookup of the golden file.
    """
    compare_pages(record, lookup)
    assert record.level == lookup.get("level", record.level)
    body = squeeze(record.body)
    missing = [text for text in lookup.get("body_contains", []) if squeeze(text) not in body]
    assert not missing, f"not in the clause body: {missing}"
    excerpt = lookup.get("body_excerpt")
    if excerpt:
        start = body.find(squeeze(excerpt["from"]))
        assert start >= 0, f"excerpt start {excerpt['from']!r} not in the clause body"
        digest = hashlib.sha256(body[start:start + excerpt["length"]].encode("utf-8")).hexdigest()
        assert digest == excerpt["sha256"], (
            f"excerpt from {excerpt['from']!r} ({excerpt['length']} characters) now hashes to {digest}; "
            "check it against the PDF page before updating the golden file")


def row_starts(rows: list[list[str]], cells: list[str]) -> bool:
    """Tell whether any row starts with the given cells.

    Args:
        rows: Table rows.
        cells: Expected first cells.

    Returns:
        True when a row starts with exactly those cells.
    """
    return any(row[:len(cells)] == cells for row in rows)


def compare_table(record: TableRecord, lookup: dict[str, Any]) -> None:
    """Compare a table with a get_table lookup.

    Args:
        record: Table read from the index.
        lookup: get_table lookup of the golden file.
    """
    compare_pages(record, lookup)
    assert len(record.rows) == lookup.get("row_count", len(record.rows))
    assert len(record.notes) == lookup.get("notes_count", len(record.notes))
    missing_rows = [cells for cells in lookup.get("rows_include", []) if not row_starts(record.rows, cells)]
    assert not missing_rows, f"no row starts with: {missing_rows}"
    present = [cells for cells in lookup.get("rows_exclude", []) if row_starts(record.rows, cells)]
    assert not present, f"unexpected row: {present}"
    cells = [squeeze(cell) for row in record.rows for cell in row]
    missing = [text for text in lookup.get("cells_contain", []) if not any(squeeze(text) in cell for cell in cells)]
    assert not missing, f"in no cell: {missing}"
    notes = squeeze(" ".join(record.notes))
    missing = [text for text in lookup.get("notes_contain", []) if squeeze(text) not in notes]
    assert not missing, f"not in the notes below the table: {missing}"


def compare_toc(records: list[ClauseRecord], lookup: dict[str, Any]) -> None:
    """Compare a clause list with a toc lookup.

    Args:
        records: Clauses from SpecIndex.toc().
        lookup: toc lookup of the golden file.
    """
    clause_ids = [record.clause_id for record in records]
    missing = [clause_id for clause_id in lookup.get("include", []) if clause_id not in clause_ids]
    assert not missing, f"not in the clause list: {missing}"
    present = [clause_id for clause_id in lookup.get("exclude", []) if clause_id in clause_ids]
    assert not present, f"unexpected in the clause list: {present}"
    if "first" in lookup:
        assert (clause_ids[0], records[0].pdf_pages[0]) == (lookup["first"], lookup["first_pdf_page"])


def run_lookup(index: SpecIndex, lookup: dict[str, Any]) -> None:
    """Read what a lookup names from the index and compare it.

    Args:
        index: Index to read.
        lookup: Lookup of the golden file.
    """
    if "get_clause" in lookup:
        compare_clause(index.get_clause(lookup["spec"], lookup["get_clause"]), lookup)
    elif "get_table" in lookup:
        compare_table(index.get_table(lookup["spec"], lookup["get_table"]), lookup)
    else:
        compare_toc(index.toc(lookup["spec"], lookup["toc"] or None, lookup.get("depth")), lookup)


def blank_table_text(record: TableRecord, lookup: dict[str, Any], key: str) -> TableRecord:
    """Return a copy of a table with the text a content check looks at blanked (row and note counts kept).

    Args:
        record: Table read from the index.
        lookup: get_table lookup of the golden file.
        key: cells_contain (blank the cells holding a fragment) or notes_contain (blank every note line).

    Returns:
        The damaged table.
    """
    if key == "notes_contain":
        return dataclasses.replace(record, notes=[""] * len(record.notes))
    fragments = [squeeze(text) for text in lookup[key]]
    rows = [["" if any(fragment in squeeze(cell) for fragment in fragments) else cell for cell in row]
            for row in record.rows]
    return dataclasses.replace(record, rows=rows)


def find_question(golden: dict[str, Any], qid: str) -> dict[str, Any]:
    """Return one question of a golden file by id.

    Args:
        golden: Parsed golden file.
        qid: Question id.

    Returns:
        The question.
    """
    return next(question for question in golden["questions"] if question["id"] == qid)


def first_lookup(golden: dict[str, Any], qid: str) -> dict[str, Any]:
    """Return the first lookup of a question.

    Args:
        golden: Parsed golden file.
        qid: Question id.

    Returns:
        The lookup (changed in place by the damage functions).
    """
    lookup: dict[str, Any] = find_question(golden, qid)["lookups"][0]
    return lookup


def drop_checks(golden: dict[str, Any]) -> None:
    """Leave the first G21 lookup with nothing to check.

    Args:
        golden: Parsed golden file (changed in place).
    """
    lookup = first_lookup(golden, "G21")
    del lookup["pdf_pages"], lookup["level"]


def empty_toc_check(golden: dict[str, Any]) -> None:
    """Replace the first G27 lookup with a toc lookup whose only check is an empty list.

    Args:
        golden: Parsed golden file (changed in place).
    """
    find_question(golden, "G27")["lookups"][0] = {"toc": "", "spec": "802.11be", "include": []}


BROKEN_FILES: list[tuple[str, Callable[[dict[str, Any]], Any]]] = [
    ("documents emptied", lambda golden: golden.update(documents={})),
    ("hash not hex", lambda golden: golden["documents"].update({"IEEE Std 802.11-2024": "abc"})),
    ("unknown top-level key", lambda golden: golden.update(extra=1)),
    ("questions removed", lambda golden: golden.pop("questions")),
    ("first without its page", lambda golden: first_lookup(golden, "G27").pop("first")),
    ("lookup without a check", drop_checks),
    ("check with an empty list", empty_toc_check),
    ("search without origin", lambda golden: find_question(golden, "G01")["agent_en"][0].pop("origin")),
    ("empty expect without absent", lambda golden: find_question(golden, "G01")["agent_en"][0].pop("absent")),
    ("blank fragment", lambda golden: first_lookup(golden, "G12").update(body_contains=[" \n\t"])),
    ("origin as list", lambda golden: find_question(golden, "G01")["agent_en"][0].update(origin=[])),
    ("origin as object", lambda golden: find_question(golden, "G01")["agent_en"][0].update(origin={})),
    ("misspelt check", lambda golden: first_lookup(golden, "G09").update(cell_contains=["x"])),
    ("pages as text", lambda golden: first_lookup(golden, "G08").update(pdf_pages="3643")),
    ("page as boolean", lambda golden: first_lookup(golden, "G08").update(pdf_pages=[True])),
    ("rows as null", lambda golden: first_lookup(golden, "G08").update(rows_include=None)),
    ("excerpt hash not hex", lambda golden: find_question(golden, "G11")["lookups"][0]["body_excerpt"].update(
        sha256="abc")),
    ("standard text pasted", lambda golden: first_lookup(golden, "G12")["body_contains"].append(
        "x" * (MAX_EXPECTED_TEXT + 1))),
]
EXCERPT_DAMAGE: list[tuple[str, Callable[[str], str]]] = [
    ("compensation states swapped", lambda body: re.sub(
        r"enabled|disabled", lambda match: "disabled" if match.group() == "enabled" else "enabled", body)),
    ("comparison reversed", lambda body: body.replace("less than", "greater than")),
    ("limit changed", lambda body: body.replace("–35 dB", "–36 dB")),
]
CLI_ZH = [pytest.param(question["cli_zh"], id=question["id"])
          for question in GOLDEN["questions"] if "cli_zh" in question]
AGENT_EN = [pytest.param(search, id=f"{question['id']}-{number}")
            for question in GOLDEN["questions"] for number, search in enumerate(question["agent_en"], start=1)]
# English searches with expected hits, checked again with known terms expanded.
AGENT_EN_FOUND = [pytest.param(search, id=f"{question['id']}-{number}")
                  for question in GOLDEN["questions"] for number, search in enumerate(question["agent_en"], start=1)
                  if isinstance(search["expect"], list) and search["expect"]]
# Known terms typed in Chinese or as abbreviations (search_terms.json), expected where the golden file's English
# search for the same topic finds it (G16, G17, G12, G28 and docs/RETRIEVAL_GOLDEN_SET.md).
EXPANDED_CHINESE = [
    pytest.param("802.11be", "EVM 限制", ["table 36-65"], id="11be-EVM-limit"),
    pytest.param("802.11be", "EVM限制", ["table 36-65"], id="11be-EVM-limit-joined"),
    pytest.param("802.11be", "EVM 上限", ["table 36-65"], id="11be-EVM-max"),
    pytest.param("802.11be", "誤差向量幅度", ["table 36-65"], id="11be-EVM-zh"),
    pytest.param("802.11be", "發射端誤差向量幅度上限", ["table 36-65"], id="11be-TX-EVM-max-zh"),
    pytest.param("802.11be", "發射誤差向量幅度限制", ["table 36-65"], id="11be-TX-EVM-limit-zh"),
    pytest.param("802.11be", "誤差向量幅度 上限", ["table 36-65"], id="11be-EVM-max-zh-spaced"),
    pytest.param("802.11-2024", "VHT 最低靈敏度", ["clause 21.3.18.1"], id="VHT-sensitivity-zh"),
    pytest.param("802.11-2024", "HE 接收靈敏度", ["clause 27.3.22.1"], id="HE-sensitivity-zh"),
    pytest.param("802.11be", "EHT RX sensitivity", ["clause 36.3.21.2"], id="EHT-sensitivity-abbr"),
    pytest.param("802.11be", "最低靈敏度", ["table 36-67"], id="EHT-sensitivity-table-zh"),
    pytest.param("802.11-2024", "HE 頻譜遮罩 2.4 GHz", ["clause 27.3.21.1"], id="HE-mask-zh"),
    pytest.param("802.11-2024", "HE 中心頻率誤差", ["clause 27.3.21.3"], id="HE-center-frequency-zh"),
    pytest.param("802.11be", "中心頻率容差", ["clause 36.3.20.3"], id="EHT-center-frequency-zh"),
    pytest.param("802.11be", "residual CFO 350 Hz", ["clause 36.3.16.3"], id="EHT-residual-CFO"),
]
LOOKUPS = [pytest.param(lookup, id=f"{question['id']}-{number}")
           for question in GOLDEN["questions"] for number, lookup in enumerate(question["lookups"], start=1)]
CONTENT_CHECKS = [pytest.param(lookup, key, id=f"{question['id']}-{number}-{key}")
                  for question in GOLDEN["questions"] for number, lookup in enumerate(question["lookups"], start=1)
                  for key in (*CONTENT_KEYS, "body_excerpt") if key in lookup]
EXCERPT_CHECKS = [pytest.param(lookup, damage, id=f"{question['id']}-{number}-{name}")
                  for question in GOLDEN["questions"] for number, lookup in enumerate(question["lookups"], start=1)
                  if "body_excerpt" in lookup for name, damage in EXCERPT_DAMAGE]


def test_golden_file_format() -> None:
    """The golden file is well formed: closed keys, types, real checks and short expected text only."""
    assert golden_problems(GOLDEN) == []


@pytest.mark.parametrize("damage", [pytest.param(damage, id=name) for name, damage in BROKEN_FILES])
def test_golden_file_format_rejects(damage: Callable[[dict[str, Any]], Any]) -> None:
    """A damaged copy of the golden file is reported (not raised), so no check can be skipped silently."""
    broken = copy.deepcopy(GOLDEN)
    damage(broken)
    assert golden_problems(broken)


@pytest.fixture(name="index", scope="module")
def fixture_index() -> SpecIndex:
    """Return the user's index when it holds the golden documents, else skip.

    Depends on the IEEE80211_SPEC_DATA environment variable (the data folder).

    Returns:
        The index the questions are checked against.
    """
    data_dir = os.environ.get(DATA_DIR_ENV, "")
    index_path = Path(data_dir) / INDEX_FILE
    if not data_dir or not index_path.is_file():
        pytest.skip(f"No index (set {DATA_DIR_ENV} to the data folder)")
    spec_index = SpecIndex(index_path)
    imported = {spec.doc_id: spec.file_sha256 for spec in spec_index.list_specs()}
    different = [doc_id for doc_id, sha256 in GOLDEN["documents"].items() if imported.get(doc_id) != sha256]
    if different:
        pytest.skip(f"The index does not hold the golden files of {different}")
    return spec_index


@pytest.mark.parametrize("search", CLI_ZH)
def test_cli_chinese_query(index: SpecIndex, search: dict[str, Any]) -> None:
    """A Chinese query typed directly into the CLI returns what the golden file records."""
    hits = index.search(search["query"], search["spec"], limit=TOP).hits
    compare_hits([f"{hit.kind} {hit.ref}" for hit in hits], search)


@pytest.mark.parametrize("search", AGENT_EN)
def test_agent_english_search(index: SpecIndex, search: dict[str, Any]) -> None:
    """An English keyword search returns what the golden file records in the first five hits."""
    hits = index.search(search["query"], search["spec"], limit=TOP).hits
    compare_hits([f"{hit.kind} {hit.ref}" for hit in hits], search)


@pytest.mark.parametrize("search", AGENT_EN_FOUND)
def test_agent_english_search_expanded(index: SpecIndex, search: dict[str, Any]) -> None:
    """With known terms expanded (the CLI and MCP default), every expected hit of an English search stays in the
    first five. The golden file records the strict search; absent and no_match describe that search only."""
    hits = index.search(search["query"], search["spec"], limit=TOP, expand=True).hits
    found = [f"{hit.kind} {hit.ref}" for hit in hits]
    missing = [ref for ref in search["expect"] if ref not in found]
    assert not missing, f"not in the first {TOP} hits with expansion: {missing}; got {found}"


@pytest.mark.parametrize(("spec", "query", "expect"), EXPANDED_CHINESE)
def test_chinese_terms_expanded(index: SpecIndex, spec: str, query: str, expect: list[str]) -> None:
    """Chinese names and abbreviations of known terms find the clause or table the English search finds."""
    strict = index.search(query, spec, limit=TOP).hits
    hits = index.search(query, spec, limit=TOP, expand=True).hits
    found = [f"{hit.kind} {hit.ref}" for hit in hits]
    missing = [ref for ref in expect if ref not in found]
    assert not missing, f"not in the first {TOP} hits with expansion: {missing}; got {found}"
    assert {(hit.doc_id, hit.ref) for hit in strict} <= {(hit.doc_id, hit.ref) for hit in
                                                         index.search(query, spec, limit=50, expand=True).hits}


@pytest.mark.parametrize("lookup", LOOKUPS)
def test_lookup(index: SpecIndex, lookup: dict[str, Any]) -> None:
    """get_clause, get_table and toc return the recorded pages, structure, numbers, fragments and excerpts."""
    run_lookup(index, lookup)


@pytest.mark.parametrize(("lookup", "key"), CONTENT_CHECKS)
def test_content_check_detects_loss(index: SpecIndex, lookup: dict[str, Any], key: str) -> None:
    """Blanking the NOTE, cell or body text a content check looks at makes the lookup fail (the check bites)."""
    if "get_clause" in lookup:
        clause = dataclasses.replace(index.get_clause(lookup["spec"], lookup["get_clause"]), body="")
        with pytest.raises(AssertionError):
            compare_clause(clause, lookup)
    else:
        table = blank_table_text(index.get_table(lookup["spec"], lookup["get_table"]), lookup, key)
        with pytest.raises(AssertionError):
            compare_table(table, lookup)


@pytest.mark.parametrize(("lookup", "damage"), EXCERPT_CHECKS)
def test_excerpt_check_detects_changed_meaning(index: SpecIndex, lookup: dict[str, Any],
                                               damage: Callable[[str], str]) -> None:
    """Swapping a condition, reversing a comparison or changing a limit inside an excerpt makes the lookup fail."""
    record = index.get_clause(lookup["spec"], lookup["get_clause"])
    damaged_body = damage(record.body)
    assert damaged_body != record.body, "the damage does not apply to this clause"
    with pytest.raises(AssertionError):
        compare_clause(dataclasses.replace(record, body=damaged_body), lookup)
