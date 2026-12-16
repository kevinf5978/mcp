"""Tests for search term expansion (terms.py, search_terms.json) and the expanded search of store / CLI / MCP.

Synthetic standards only; the real-index checks are in test_golden_retrieval.py.
"""
from __future__ import annotations

import copy
import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from ieee80211_spec import cli, terms
from ieee80211_spec.paths import INDEX_FILE
from ieee80211_spec.store import SpecError, SpecIndex, build_fts_query, import_documents, search_query
from ieee80211_spec.terms import TermsError, expand_query, load_terms
from tests.test_store import make_spec

SHIPPED: dict[str, Any] = json.loads(terms.TERMS_FILE.read_text(encoding="utf-8"))
SECRET = "SECRETALIAS"


def write_terms(tmp_path: Path, data: Any) -> Path:
    """Write a term file and return its path."""
    path = tmp_path / "terms.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def fts_runs(fts_query: str) -> None:
    """Run an FTS5 query on an empty table: it must be valid syntax."""
    with sqlite3.connect(":memory:") as connection:
        connection.execute("CREATE VIRTUAL TABLE t USING fts5(body, tokenize='unicode61 remove_diacritics 2')")
        connection.execute("INSERT INTO t VALUES ('transmitter constellation error')")
        connection.execute("SELECT * FROM t WHERE t MATCH ?", [fts_query]).fetchall()


@pytest.mark.parametrize(("query", "phrase"), [
    ("EVM", "transmitter constellation error"),
    ("誤差向量幅度", "relative constellation error"),
    ("发射端误差向量幅度", "transmitter constellation error"),
    ("發射端誤差向量幅度", "transmitter constellation error"),
    ("RX sensitivity", "receiver minimum input sensitivity"),
    ("接收靈敏度", "minimum input sensitivity"),
    ("最低靈敏度", "minimum input sensitivity"),
    ("SEM", "transmit spectral mask"),
    ("頻譜遮罩", "spectral mask"),
    ("中心頻率誤差", "transmit center frequency tolerance"),
    ("頻率容差", "center frequency tolerance"),
    ("CFO", "carrier frequency offset"),
    ("error vector magnitude", "transmitter constellation error"),
])
def test_shipped_terms_expand(query: str, phrase: str) -> None:
    """The shipped file maps each required name to the standard's wording, and keeps the name as typed."""
    expansion = expand_query(query)
    assert expansion is not None
    assert f'"{phrase}"' in expansion.fts_query
    assert expansion.notes[0].startswith(f"{query} -> ")
    fts_runs(expansion.fts_query)


def test_letters_match_whole_words_in_any_case() -> None:
    """Typed "evm" is the alias EVM; EVMs, xEVM and EVM_1 are other words and stay strict."""
    assert expand_query("evm") is not None
    assert expand_query("Rx Sensitivity") is not None
    for query in ("EVMs", "xEVM", "EVM_1", "SEMI", "CFOs", "SEM2"):
        assert expand_query(query) is None, query


def test_chinese_matches_without_spaces_and_mixed_with_letters() -> None:
    """Chinese aliases match inside longer Chinese text; EVM限制 and EVM 限制 are one alias; other words are kept."""
    for query in ("EVM 限制", "EVM限制", "evm,限制", "EVM 上限"):
        expansion = expand_query(query)
        assert expansion is not None and len(expansion.notes) == 1, query
        assert "required as typed" not in expansion.notes[-1]
    joined = expand_query("誤差向量幅度EVM")
    assert joined is not None and len(joined.notes) == 2  # two aliases of the same term, both required
    inside = expand_query("HE頻譜遮罩的上限")
    assert inside is not None
    assert inside.fts_query.startswith('"HE" AND (')
    assert inside.fts_query.endswith(' AND "的上限"')
    assert inside.notes[-1] == "required as typed: HE 的上限"


def test_matched_text_that_differs_from_the_alias(tmp_path: Path) -> None:
    """Case folding (ſ is s, İ is i) and optional spaces make the matched text differ from the alias: no KeyError."""
    for query in ("RX ſensitivity", "RX sensİtivity"):
        expansion = expand_query(query)
        assert expansion is not None and '"receiver minimum input sensitivity"' in expansion.fts_query, query
    path = write_terms(tmp_path, {"format": terms.TERMS_FORMAT, "terms": [
        {"id": "a", "aliases": ["頻譜 遮罩", "EVM（限制）", "中文 abc-def"], "search": ["spectral mask"]}]})
    for query in ("頻譜遮罩", "evm限制", "EVM 限制", "中文abc def", "中文 ABC_def"):
        expansion = expand_query(query, path)
        assert expansion is not None and expansion.fts_query.endswith(' OR "spectral mask")'), query


def test_whole_chinese_evm_limit_aliases() -> None:
    """誤差向量幅度上限 / 發射端誤差向量幅度 限制 ... are aliases as a whole, with or without the space; 限制 and 上限
    with other terms, and other unknown conditions, stay required words."""
    for query in ("誤差向量幅度上限", "誤差向量幅度限制", "誤差向量幅度 上限", "發射端誤差向量幅度上限",
                  "發射端誤差向量幅度 限制", "發射誤差向量幅度限制", "發射誤差向量幅度 上限"):
        expansion = expand_query(query)
        assert expansion is not None and expansion.notes == (expansion.notes[0],), query
    other = expand_query("頻譜遮罩 上限")
    assert other is not None and other.notes[-1] == "required as typed: 上限"
    condition = expand_query("發射端誤差向量幅度上限 320 MHz")
    assert condition is not None and condition.notes[-1] == "required as typed: 320 MHz"


def test_chinese_evm_and_cfo_find_text_with_only_the_abbreviation(tmp_path: Path) -> None:
    """A clause that writes only EVM or CFO is found by the Chinese names; the strict search stays as typed."""
    path = tmp_path / "data" / INDEX_FILE
    import_documents(path, [make_spec(body="the EVM of each tone\nthe CFO estimate")])
    index = SpecIndex(path)
    for query in ("誤差向量幅度", "發射端誤差向量幅度 上限", "載波頻率偏移"):
        assert [hit.ref for hit in index.search(query, expand=True).hits] == ["9.2"], query
        assert not index.search(query).hits, query
    typed = expand_query("EVM")
    assert typed is not None and typed.fts_query.count('"EVM"') == 1


def test_unknown_words_and_conditions_stay_required() -> None:
    """Words that are not aliases (11be, numbers, units, Chinese) are required as typed, in their place."""
    expansion = expand_query("11be EVM 限制 320 MHz")
    assert expansion is not None
    assert expansion.fts_query.startswith('"11be" AND (')
    assert expansion.fts_query.endswith(' AND "320" AND "MHz"')
    assert expansion.notes[-1] == "required as typed: 11be 320 MHz"
    fts_runs(expansion.fts_query)


def test_longest_alias_wins_and_residual_cfo_keeps_its_meaning() -> None:
    """residual CFO is its own term: not CFO, and CFO is not the center frequency tolerance."""
    residual = expand_query("residual CFO")
    assert residual is not None
    assert residual.fts_query == '(("residual" AND "CFO") OR "residual carrier frequency offset")'
    cfo = expand_query("CFO")
    assert cfo is not None
    assert cfo.fts_query == '("CFO" OR "carrier frequency offset")'
    assert "tolerance" not in cfo.fts_query
    evm_limit = expand_query("EVM 限制")
    assert evm_limit is not None
    assert evm_limit.fts_query.startswith('(("EVM" AND "限制") OR ')


def test_no_alias_gives_the_strict_query() -> None:
    """Without an alias nothing changes: same FTS5 text (so the same ranking and cursors) and no notes."""
    for query in ("transmit spectral mask 2.4 GHz", "1024-QAM", "11ax 頻寬"):
        assert expand_query(query) is None
        assert search_query(query, expand=True) == (build_fts_query(query), ())
    with pytest.raises(SpecError, match="at least one word"):
        search_query("?!", expand=True)


def test_operators_in_queries_and_term_files_stay_plain_words(tmp_path: Path) -> None:
    """FTS5 syntax typed by the user or written in the term file is quoted away."""
    expansion = expand_query('EVM OR NEAR( "x" * col:y AND')
    assert expansion is not None
    fts_runs(expansion.fts_query)
    assert "NEAR(" not in expansion.fts_query and "*" not in expansion.fts_query
    path = write_terms(tmp_path, {"format": terms.TERMS_FORMAT, "terms": [
        {"id": "x", "aliases": ['foo"bar'], "search": ['a" OR b*', "NEAR(c d)", "col:e"]}]})
    hostile = expand_query('foo"bar', path)
    assert hostile is not None
    assert hostile.fts_query == '(("foo" AND "bar") OR "a OR b" OR "NEAR c d" OR "col e")'
    fts_runs(hostile.fts_query)


def test_search_phrases_are_not_expanded_again(tmp_path: Path) -> None:
    """A search phrase that is another term's alias is searched as written: expansion is one pass."""
    path = write_terms(tmp_path, {"format": terms.TERMS_FORMAT, "terms": [
        {"id": "a", "aliases": ["foo"], "search": ["bar"]},
        {"id": "b", "aliases": ["bar"], "search": ["foo", "baz"]}]})
    expansion = expand_query("foo", path)
    assert expansion is not None and expansion.fts_query == '("foo" OR "bar")'


def test_edited_term_file_is_read_again(tmp_path: Path) -> None:
    """A long-running server sees an edited term file at the next search."""
    data: dict[str, Any] = {"format": terms.TERMS_FORMAT,
                            "terms": [{"id": "a", "aliases": ["foo"], "search": ["bar"]}]}
    path = write_terms(tmp_path, data)
    assert expand_query("qux", path) is None
    data["terms"][0]["aliases"].append("quxx")
    data["terms"][0]["aliases"].append("qux")
    write_terms(tmp_path, data)
    assert expand_query("qux", path) is not None


def first_term(data: dict[str, Any]) -> dict[str, Any]:
    """Return the first term of a term file."""
    term: dict[str, Any] = data["terms"][0]
    return term


BROKEN: list[tuple[str, Callable[[dict[str, Any]], Any], str]] = [
    ("wrong format", lambda data: data.update(format="other"), '"format"'),
    ("unknown root key", lambda data: data.update({SECRET: 1}), "unknown top-level key"),
    ("no terms", lambda data: data.update(terms=[]), '"terms"'),
    ("term not an object", lambda data: data["terms"].append(SECRET), "terms[6] must be an object"),
    ("unknown term key", lambda data: first_term(data).update({SECRET: []}), "terms[0] has an unknown key"),
    ("no id", lambda data: first_term(data).pop("id"), 'terms[0]."id"'),
    ("repeated id", lambda data: data["terms"][1].update(id="evm"), 'terms[1]."id" repeats'),
    ("note not text", lambda data: first_term(data).update(note=1), 'terms[0]."note"'),
    ("empty aliases", lambda data: first_term(data).update(aliases=[]), 'terms[0]."aliases" must be'),
    ("blank alias", lambda data: first_term(data)["aliases"].append(" "), 'terms[0]."aliases"[16]'),
    ("alias without letters", lambda data: first_term(data)["aliases"].append("--"), "has no letter"),
    ("alias not text", lambda data: first_term(data)["aliases"].append(5), 'terms[0]."aliases"[16]'),
    ("search without words", lambda data: first_term(data)["search"].append("*"),
     'terms[0]."search"[4] has no word'),
    ("missing search", lambda data: first_term(data).pop("search"), 'terms[0]."search"'),
    ("alias twice, other case and spacing", lambda data: data["terms"][1]["aliases"].append(f"{SECRET} x"),
     "already an alias"),
]


@pytest.mark.parametrize(("damage", "where"), [pytest.param(damage, where, id=name) for name, damage, where in BROKEN])
def test_invalid_term_files_name_the_place_not_the_text(
    tmp_path: Path, damage: Callable[[dict[str, Any]], Any], where: str
) -> None:
    """Each kind of damage is reported with its place in the file; the alias texts are not quoted."""
    data = copy.deepcopy(SHIPPED)
    first_term(data)["aliases"].append(f"{SECRET}  X")
    load_terms(write_terms(tmp_path, data))  # the starting point is valid
    damage(data)
    with pytest.raises(TermsError) as raised:
        load_terms(write_terms(tmp_path, data))
    assert where in str(raised.value)
    assert SECRET not in str(raised.value)


def test_unreadable_term_files(tmp_path: Path) -> None:
    """Missing file, bad JSON and bad encoding give short reasons with the place."""
    with pytest.raises(TermsError, match="cannot be read"):
        load_terms(tmp_path / "missing.json")
    path = tmp_path / "bad.json"
    path.write_text('{"format": ', encoding="utf-8")
    with pytest.raises(TermsError, match=r"not valid JSON \(line 1, column 12\)"):
        load_terms(path)
    path.write_bytes('{"format": "頻譜"}'.encode("big5"))
    with pytest.raises(TermsError, match="not UTF-8"):
        load_terms(path)


def test_shipped_file_is_valid_and_narrow() -> None:
    """The shipped file loads, and no alias is a single generic Chinese word that would widen other searches."""
    compiled = load_terms()
    for generic in ("限制", "上限", "遮罩", "靈敏度", "容差", "誤差"):
        assert (generic,) not in compiled.aliases


@pytest.fixture(name="index")
def fixture_index(tmp_path: Path) -> SpecIndex:
    """Two synthetic standards in the data folder tmp_path / "data", both in the standard's wording."""
    path = tmp_path / "data" / INDEX_FILE
    import_documents(path, [
        make_spec("IEEE Std 802.11zz-2030", body="The transmitter constellation error shall not exceed\n"
                                                 "the EVM test uses 320 MHz\nspectral mask level"),
        make_spec("IEEE Std 802.11yy-2031", body="relative constellation error table\nEVM for 20 MHz"),
    ])
    return SpecIndex(path)


def refs(index: SpecIndex, query: str, expand: bool, doc_id: str | None = None) -> set[tuple[str, str]]:
    """Return the (standard, reference) pairs of all hits."""
    return {(hit.doc_id, hit.ref) for hit in index.search(query, doc_id, limit=50, expand=expand).hits}


def test_store_default_is_strict_and_expansion_finds_chinese(index: SpecIndex) -> None:
    """SpecIndex.search() stays strict by default; with expand Chinese names find the standard's wording."""
    assert not index.search("誤差向量幅度").hits
    assert not index.search("誤差向量幅度").notes
    page = index.search("誤差向量幅度", expand=True)
    assert {hit.doc_id for hit in page.hits} == {"IEEE Std 802.11zz-2030", "IEEE Std 802.11yy-2031"}
    assert page.notes and page.notes[0].startswith("誤差向量幅度 -> ")


@pytest.mark.parametrize("query", ["EVM", "EVM 320 MHz", "spectral mask", "evm 20", "residual CFO", "EVM 限制"])
def test_expanded_hits_include_every_strict_hit(index: SpecIndex, query: str) -> None:
    """The alias as typed is one of the choices: the strict hits are always among the expanded ones."""
    assert refs(index, query, expand=False) <= refs(index, query, expand=True)


def test_expansion_keeps_conditions_and_the_standard_filter(index: SpecIndex) -> None:
    """Unknown words and numbers stay required, and --spec still restricts the standard."""
    assert refs(index, "誤差向量幅度 320", expand=True) == {("IEEE Std 802.11zz-2030", "9.2")}
    assert not refs(index, "誤差向量幅度 nonexistentword", expand=True)
    assert not refs(index, "11be EVM 限制", expand=True)  # 11be is a required word: use --spec 11be instead
    assert {doc for doc, _ in refs(index, "EVM 限制", expand=True, doc_id="11yy")} == {"IEEE Std 802.11yy-2031"}


def test_expanded_search_pages_and_cursors(index: SpecIndex) -> None:
    """Pages of an expanded search join without gaps; strict and expanded cursors are not interchangeable,
    and a query without an alias has the same cursor either way."""
    full = [(hit.doc_id, hit.ref) for hit in index.search("誤差向量幅度", limit=50, expand=True).hits]
    paged, cursor = [], None
    while True:
        page = index.search("誤差向量幅度", limit=1, cursor=cursor, expand=True)
        assert page.notes
        paged += [(hit.doc_id, hit.ref) for hit in page.hits]
        cursor = page.next_cursor
        if cursor is None:
            break
    assert paged == full and len(full) == len(set(full)) >= 2
    first = index.search("EVM", limit=1, expand=True)
    with pytest.raises(SpecError, match="another request"):
        index.search("EVM", limit=1, cursor=first.next_cursor)
    assert index.search("constellation", limit=1).next_cursor == \
        index.search("constellation", limit=1, expand=True).next_cursor


def test_broken_term_file_explains_the_strict_fallback(index: SpecIndex, tmp_path: Path,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    """A broken term file stops expanded searches with a fix hint that quotes no query; strict searches still work."""
    broken = tmp_path / "broken.json"
    broken.write_text("{", encoding="utf-8")
    monkeypatch.setattr(terms, "TERMS_FILE", broken)
    with pytest.raises(SpecError, match="--strict") as raised:
        index.search(f"EVM {SECRET}", expand=True)
    assert "not valid JSON" in str(raised.value) and SECRET not in str(raised.value)
    assert SECRET not in raised.value.redacted
    assert index.search("EVM").hits


def test_cli_expands_by_default_and_strict_turns_it_off(index: SpecIndex, tmp_path: Path,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    """The CLI search expands known terms and lists them first; --strict prints the old answer."""
    assert index.list_specs()
    monkeypatch.setenv(cli.DATA_DIR_ENV, str(tmp_path / "data"))
    expanded = cli.run(["search", "頻譜遮罩"])
    assert expanded.startswith("Searched known terms also in the standard's wording (search_terms.json):\n"
                               "- 頻譜遮罩 -> 頻譜遮罩 | transmit spectral mask | spectral mask\n\n1. ")
    assert cli.run(["search", "頻譜遮罩", "--strict"]).startswith("No match")
    assert cli.run(["search", "spectral", "mask"]) == cli.run(["search", "spectral", "mask", "--strict"])
    none = cli.run(["search", "誤差向量幅度", "nonexistentword"])
    assert "- required as typed: nonexistentword\n\nNo match" in none
