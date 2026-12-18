"""Tests for loose candidates (candidates.py) on a synthetic index; vectors are mocked."""
from __future__ import annotations

from pathlib import Path

import pytest

from ieee80211_spec import candidates, cli, vectors
from ieee80211_spec.candidates import find_candidates, search_text, split_query
from ieee80211_spec.document import Clause, SpecDocument, SpecTable
from ieee80211_spec.render import CANDIDATES_HEADER, render_hits
from ieee80211_spec.store import ImportedSpec, SearchHit, SpecError, SpecIndex, import_documents

ZZ, YY = "IEEE Std 802.11zz-2030", "IEEE Std 802.11yy-2031"
NO_MATCH = "No match: no clause or table contains every word."


def imported(doc_id: str, clauses: list[Clause], tables: list[SpecTable]) -> ImportedSpec:
    """Wrap clauses and tables as an imported standard."""
    return ImportedSpec(SpecDocument(doc_id, 40, clauses, tables), f"{doc_id[-7:]}.pdf", "ab" * 32)


@pytest.fixture(name="index")
def fixture_index(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SpecIndex:
    """Two synthetic standards about preambles; no vector folder."""
    monkeypatch.delenv(vectors.VECTOR_DIR_ENV, raising=False)
    zz = [
        Clause("9", "Physical layer", [10], ["9"], ["general text"]),
        Clause("9.2", "Preamble puncturing", [11], ["10"], ["The punctured preamble pattern applies to 320 MHz."]),
        Clause("9.3", "Preamble format", [12], ["11"], ["The preamble has a legacy part."]),
        Clause("9.4", "Transmit spectral mask", [13], ["12"], ["The transmit spectral mask for 1024 QAM."]),
        *(Clause(f"9.{number}", f"Preamble item {number}", [14], ["13"], [f"preamble text {number}"])
          for number in range(5, 13)),
    ]
    table = SpecTable("9-7", "Allowed values", "9.4", [13], ["12"], [("Kind", "Limit"), ("A", "–5")])
    yy = [Clause("5.1", "Preamble puncturing", [5], ["4"], ["The punctured preamble in yy."])]
    path = tmp_path / "data" / "spec.sqlite"
    import_documents(path, [imported(ZZ, zz, [table]), imported(YY, yy, [])])
    return SpecIndex(path)


def candidate_part(text: str) -> str:
    """Return the candidate section of an answer."""
    assert CANDIDATES_HEADER in text
    return text[text.index(CANDIDATES_HEADER):]


def test_split_query_finds_wording_standards_and_unknown_text() -> None:
    """Chinese words become English wording, standard names are taken out, unknown Chinese is kept aside."""
    conditions, dropped, standards = split_query("11be 前導碼打洞的規定 1024")
    assert [c.label for c in conditions] == ["前導碼->preamble", "打洞->punctured | puncturing", "1024"]
    assert [c.strong for c in conditions] == [True, True, False]
    assert conditions[1].fts == '("punctured" OR "puncturing")'
    assert dropped == ["的規定"] and standards == ["11be"]
    assert split_query("802.11be-2024 EVM")[2] == ["11be-2024"]
    assert split_query("802.11-2024 mask")[2] == ["802.11-2024"]
    assert split_query("802.11 mask")[2] == ["802.11"]
    assert [c.label for c in split_query("Wi-Fi 7 遮罩")[0]] == ["Wi-Fi 7->EHT", "遮罩->mask"]
    evm = split_query("EVM 限制 的 a 802")[0]
    assert evm[0].label == "EVM 限制" and evm[0].fts.startswith("(") and [c.strong for c in evm] == [True, False, False]


def test_vocabulary_aliases_are_unique() -> None:
    """A Chinese word maps to one English wording only."""
    aliases = [alias for entry in candidates.VOCABULARY for alias in entry[0]]
    assert len(aliases) == len(set(aliases))


def test_exact_hits_strict_and_later_pages_are_unchanged(index: SpecIndex) -> None:
    """Hits, --strict / expand false and cursors give exactly the search answer, without candidates."""
    for query, expand in (("preamble", True), ("前導碼打洞", False), ("preamble", False)):
        assert search_text(index, query, None, 3, None, expand) == render_hits(index.search(query, None, 3, None,
                                                                                            expand=expand))
    page = index.search("preamble", None, 2)
    later = search_text(index, "preamble", None, 2, page.next_cursor, True)
    assert later == render_hits(index.search("preamble", None, 2, page.next_cursor, expand=True))


def test_cursor_skips_candidates(index: SpecIndex) -> None:
    """A later page (cursor given) never adds candidates, even when it is empty."""
    page = index.search("puncturing", None, 1)
    assert page.next_cursor
    text = search_text(index, "puncturing", None, 1, page.next_cursor, True)
    assert CANDIDATES_HEADER not in text


def test_chinese_query_gets_labelled_candidates_after_no_match(index: SpecIndex) -> None:
    """The No match text stays; candidates follow in their own section, with the named standard as filter."""
    text = search_text(index, "11zz 前導碼打洞的規定", None, 10, None, True)
    assert text.startswith(NO_MATCH)
    part = candidate_part(text)
    assert "- Not searched (no known English wording): 的規定" in part
    assert f"- Standard named in the query used as the spec filter: 11zz -> {ZZ}." in part
    lines = [line for line in part.splitlines() if line.startswith("C")]
    assert lines[0] == f"C1. {ZZ}, clause 9.2 Preamble puncturing [has: 前導碼->preamble, 打洞->punctured | puncturing]"
    assert len(lines) == 3  # one with both words, then at most MAX_LOOSE with one word left out
    assert all(ZZ in line for line in lines) and "not required: 打洞->punctured | puncturing" in lines[1]
    assert "cursor" not in part and "[More results" not in part


def test_candidates_are_limited(index: SpecIndex) -> None:
    """At most min(limit, 5) candidates."""
    for limit, expected in ((10, 5), (2, 2), (1, 1)):
        found = find_candidates(index, "前導碼 說明", None, limit)
        assert found is not None and len(found.items) == expected


def test_weak_conditions_never_search_alone(index: SpecIndex) -> None:
    """Numbers and general words are left out before they could be searched alone."""
    assert find_candidates(index, "1024 是 什麼", None, 5) == candidates.Candidates((), (
        "Not searched (no known English wording): 是 什麼",))
    found = find_candidates(index, "遮罩 1024 最大", None, 5)
    assert found is not None
    assert [(item.hit.ref, item.basis) for item in found.items] == [
        ("9.4", "has: 遮罩->mask; not required: 1024, 最大->maximum")]


def test_english_only_query_keeps_its_words(index: SpecIndex) -> None:
    """An English query only gets the named standard turned into the filter; no words are dropped."""
    exact = search_text(index, "preamble nonexistentword", None, 10, None, True)
    assert exact == render_hits(index.search("preamble nonexistentword", None, 10, expand=True))
    text = search_text(index, "11zz preamble puncturing", None, 10, None, True)
    lines = [line for line in candidate_part(text).splitlines() if line.startswith("C")]
    assert lines == [f"C1. {ZZ}, clause 9.2 Preamble puncturing [has: preamble, puncturing]"]


def test_named_standards_that_do_not_fit(index: SpecIndex) -> None:
    """A standard name that is not imported, or conflicts with spec, is reported and not used."""
    found = find_candidates(index, "11xx 前導碼打洞", None, 5)
    assert found is not None and "(11xx) is not imported; not used" in found.notes[0]
    assert not found.items  # no other standard stands in for one that is not imported
    found = find_candidates(index, "11xx 11zz 前導碼打洞", None, 5)
    assert found is not None and "(11xx) is not imported; not used" in found.notes[0]
    assert found.items and {item.hit.doc_id for item in found.items} == {ZZ}
    found = find_candidates(index, "11zz 前導碼打洞", "11yy", 5)
    assert found is not None and f"spec restricts to {YY}" in found.notes[0]
    assert {item.hit.doc_id for item in found.items} == {YY}
    with pytest.raises(SpecError):
        search_text(index, "前導碼", "11qq", 5, None, True)


BASE, BE = "IEEE Std 802.11-2024", "IEEE Std 802.11be-2024"


@pytest.fixture(name="real_names")
def fixture_real_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SpecIndex:
    """A base standard and an amendment named like the real ones, each with a preamble clause."""
    monkeypatch.delenv(vectors.VECTOR_DIR_ENV, raising=False)
    path = tmp_path / "names" / "spec.sqlite"
    import_documents(path, [
        imported(BASE, [Clause("17.3", "Preamble", [1], ["1"], ["The short preamble at 11 Mb/s."])], []),
        imported(BE, [Clause("36.3", "Preamble", [1], ["1"], ["The EHT preamble."])], []),
    ])
    return SpecIndex(path)


def test_standard_names_need_the_whole_amendment_code(real_names: SpecIndex) -> None:
    """11b and 11ax mean the base standard (never 11be), 11be the amendment; a standard not imported, or a name
    that fits several, is not used; units such as 11Mbps stay words."""
    docs = [BASE, BE]
    expected = {"11b": [BASE], "11ax": [BASE], "11be": [BE], "11bn": [], "802.11": [BASE], "802.11-2024": [BASE],
                "11be-2024": [BE], "11be-2020": [], "2024": [BASE, BE]}
    assert {name: candidates.named_documents(name, docs) for name in expected} == expected
    for query, standards in (("11b 前導碼", ["11b"]), ("802.11-2024 前導碼", ["802.11-2024"]),
                             ("802.11be-2024 前導碼", ["11be-2024"]), ("11BE 前導碼", ["11be"]),
                             ("2024 版本 前導碼", ["2024"]), ("802.11s mesh", ["11s"])):
        assert split_query(query)[2] == standards, query
    for unit in ("11Mbps", "11Mb/s", "11ms", "11dB", "11db", "11us"):
        conditions, _, standards = split_query(f"{unit} 前導碼")
        assert not standards and conditions[0].label == unit.split("/", maxsplit=1)[0], unit
    found = find_candidates(real_names, "11b 前導碼", None, 5)
    filter_note = f"Standard named in the query used as the spec filter: 11b -> {BASE}."
    assert found is not None and found.notes == (filter_note,)
    assert [item.hit.doc_id for item in found.items] == [BASE]
    for query in ("11bn 前導碼", "11be-2020 前導碼", "11qz 前導碼"):  # not imported, wrong year, unknown amendment
        found = find_candidates(real_names, query, None, 5)
        assert found is not None and "is not imported; not used" in found.notes[0] and not found.items, query
    text = search_text(real_names, "11bn 前導碼", None, 3, None, True)
    assert text.startswith("No match") and text.endswith("No candidates found.") and "C1." not in text
    found = find_candidates(real_names, "11ax 和 11be 前導碼", None, 5)
    assert found is not None and f"names several standards ({BASE}, {BE}); all imported" in found.notes[-1]
    assert {item.hit.doc_id for item in found.items} == {BASE, BE}
    found = find_candidates(real_names, "2024 前導碼", None, 5)
    assert found is not None and "(2024) fits several imported standards; not used." in found.notes[-1]
    found = find_candidates(real_names, "11b 前導碼", "11be", 5)
    assert found is not None and f"spec restricts to {BE}" in found.notes[0]
    assert [item.hit.doc_id for item in found.items] == [BE]


def test_repeated_conditions_and_relaxed_searches_are_bounded(index: SpecIndex,
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    """A condition typed twice is searched once; a long query runs a few searches, not one per word."""
    assert [c.label for c in split_query("前導碼 preamble 前導碼")[0]] == ["前導碼->preamble"]
    calls: list[str] = []
    match = index.match

    def counted(fts: str, doc_id: str = "", limit: int = 5) -> list[SearchHit]:
        """Count the searches."""
        calls.append(fts)
        return match(fts, doc_id, limit)

    monkeypatch.setattr(index, "match", counted)
    found = find_candidates(index, "前導碼 打洞 頻寬 調變 編碼率 子載波 導頻 天線 波束成形 1024", None, 5)
    # 9 strong conditions: every condition, the strong ones, then MAX_RELAXED (not 9) with one left out; then
    # MAX_TOPICS (not one per word pair) short topics, each one phrase
    assert len(calls) == 2 + candidates.MAX_RELAXED + candidates.MAX_TOPICS == 14
    assert all("1024" not in fts for fts in calls[1:])  # the weak condition is left out after the first search
    assert all(" AND " not in fts and " OR " not in fts for fts in calls[-candidates.MAX_TOPICS:])
    calls.clear()
    found = find_candidates(index, "前導碼 打洞 1024", None, 5)
    assert found is not None and len(calls) <= 2 + candidates.MAX_RELAXED + candidates.MAX_TOPICS
    both = "has: 前導碼->preamble, 打洞->punctured | puncturing; not required: 1024"
    assert {(item.hit.ref, item.basis) for item in found.items[:2]} == {("9.2", both), ("5.1", both)}
    assert [item.basis for item in found.items[2:]] == [  # MAX_LOOSE candidates without "punctured"
        "has: 前導碼->preamble; not required: 打洞->punctured | puncturing, 1024"] * candidates.MAX_LOOSE


def test_vectors_fill_remaining_places(index: SpecIndex, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Vector hits come after word candidates, without duplicates, with titles and their score."""
    calls = []

    def fake_search(db: Path, query: str, doc_id: str = "", top: int = 5) -> list[vectors.VectorHit]:
        calls.append((db, query, doc_id, top))
        return [(ZZ, "clause", "9.2", 0.9), (ZZ, "table", "9-7", 0.8), (ZZ, "clause", "9.3", 0.7)]

    monkeypatch.setenv(vectors.VECTOR_DIR_ENV, str(tmp_path / "vec"))
    monkeypatch.setattr(vectors, "vector_search", fake_search)
    found = find_candidates(index, "11zz 遮罩規則", None, 3)
    assert found is not None
    assert [(i.hit.ref, i.basis) for i in found.items] == [
        ("9.4", "has: 遮罩->mask"), ("9.2", "similar meaning (vector score 0.900); no word checked"),
        ("9-7", "similar meaning (vector score 0.800); no word checked")]
    assert found.items[2].hit.title == "Allowed values"
    assert calls == [(index.db_path, "11zz 遮罩規則", ZZ, 3)]
    text = search_text(index, "完全無關的問題", None, 1, None, True)
    assert "C1. IEEE Std 802.11zz-2030, clause 9.2 Preamble puncturing [similar meaning" in text


def test_no_vectors_for_standards_not_imported(real_names: SpecIndex, tmp_path: Path,
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    """With vectors set up, a query naming only standards that are not imported still searches nothing."""
    calls: list[str] = []

    def fake_search(db: Path, query: str, doc_id: str = "", top: int = 5) -> list[vectors.VectorHit]:
        """Record the call."""
        calls.append(f"{db}|{query}|{doc_id}|{top}")
        return [(BE, "clause", "36.3", 0.9)]

    monkeypatch.setenv(vectors.VECTOR_DIR_ENV, str(tmp_path / "vec"))
    monkeypatch.setattr(vectors, "vector_search", fake_search)
    found = find_candidates(real_names, "11bn 前導碼", None, 5)
    assert found is not None and not found.items and not calls
    found = find_candidates(real_names, "11bn 11be 完全無關", None, 5)  # one named standard is imported
    assert found is not None and calls and calls[0].endswith(f"|{BE}|5")


def test_vector_problems_are_noted(index: SpecIndex, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Unusable or failing vectors add one note; word candidates remain; without the setting nothing is tried."""
    def unavailable(*_args: object, **_kwargs: object) -> list[vectors.VectorHit]:
        raise vectors.VectorUnavailable("the vectors were built from another index; rebuild them")

    def broken(*_args: object, **_kwargs: object) -> list[vectors.VectorHit]:
        raise RuntimeError("secret query text")

    monkeypatch.setattr(vectors, "vector_search", broken)
    assert "Meaning-based" not in search_text(index, "遮罩規則", None, 5, None, True)  # setting not given
    monkeypatch.setenv(vectors.VECTOR_DIR_ENV, str(tmp_path / "vec"))
    text = search_text(index, "遮罩規則", None, 5, None, True)
    assert "- Meaning-based candidates failed (RuntimeError)." in text and "secret" not in text
    assert "C1. IEEE Std 802.11zz-2030, clause 9.4" in text
    monkeypatch.setattr(vectors, "vector_search", unavailable)
    text = search_text(index, "遮罩規則", None, 5, None, True)
    assert "- Meaning-based candidates not available: the vectors were built from another index; rebuild them." in text
    text = search_text(index, "完全無關", None, 5, None, True)
    assert text.endswith("No candidates found.")


def test_cli_search_gives_candidates_and_strict_does_not(index: SpecIndex, monkeypatch: pytest.MonkeyPatch) -> None:
    """The CLI prints the same text as search_text(); --strict prints the plain No match answer."""
    monkeypatch.setenv(cli.DATA_DIR_ENV, str(index.db_path.parent))
    monkeypatch.setattr(cli, "resolve_index_path", lambda _data_dir: index.db_path)
    assert cli.run(["search", "11zz", "前導碼打洞"]) == search_text(index, "11zz 前導碼打洞", None, 10, None, True)
    assert cli.run(["search", "11zz", "前導碼打洞", "--strict"]).startswith(NO_MATCH)
    assert CANDIDATES_HEADER not in cli.run(["search", "11zz", "前導碼打洞", "--strict"])


@pytest.fixture(name="topics")
def fixture_topics(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SpecIndex:
    """A general rule titled with a short topic, and special cases that hold every word of a long question."""
    monkeypatch.delenv(vectors.VECTOR_DIR_ENV, raising=False)
    clauses = [
        Clause("4.1", "Element setting", [1], ["1"], ["A station shall not alter the element setting within a frame."]),
        *(Clause(f"7.{number}", f"Training procedure {number}", [2], ["2"],
                 [f"In procedure {number} a XYZ station may change its element configuration in the training field; "
                  "a change of the element configuration is reported."]) for number in range(1, 8)),
        Clause("8.1", "Counters", [3], ["3"], ["The counter is updated during transmission of a frame."]),
    ]
    path = tmp_path / "topics" / "spec.sqlite"
    import_documents(path, [imported(ZZ, clauses, [])])
    return SpecIndex(path)


def candidate_refs(text: str) -> list[str]:
    """Return the clause or table numbers of the candidate lines of an answer."""
    return [line.split(", ", 1)[1].split()[1] for line in candidate_part(text).splitlines() if line.startswith("C")]


def test_long_query_with_hits_gets_the_general_rule_on_a_short_topic(topics: SpecIndex) -> None:
    """Hits that all hold special cases stay unchanged; the general rule follows as a short-topic candidate (with
    the variant wording), never repeating a hit; strict, short queries and later pages get no candidates."""
    query = "change element configuration XYZ"
    page = topics.search(query, None, 3, expand=True)
    assert page.hits and all(hit.ref.startswith("7.") for hit in page.hits)
    text = search_text(topics, query, None, 3, None, True)
    assert text.startswith(render_hits(page))
    lines = [line for line in candidate_part(text).splitlines() if line.startswith("C")]
    assert f'C1. {ZZ}, clause 4.1 Element setting [short topic: "element setting"]' in lines
    assert not set(candidate_refs(text)) & {hit.ref for hit in page.hits}
    assert search_text(topics, query, None, 3, None, False) == render_hits(topics.search(query, None, 3))
    assert CANDIDATES_HEADER not in search_text(topics, query, None, 3, page.next_cursor, True)
    assert find_candidates(topics, "element configuration", None, 3, tuple(page.hits)) is None  # short query
    other = "element setting changed during frame transmission"
    assert "4.1" in candidate_refs(search_text(topics, other, None, 3, None, True))


def test_chinese_wording_makes_short_topics() -> None:
    """Chinese general words have English wording, so a Chinese question also reaches the short topic."""
    conditions = split_query("XYZ 元件 設定 期間 改變")[0]
    assert [c.wordings for c in conditions if c.wordings][1:] == [("setting", "configuration"), ("during",),
                                                                  ("change", "changed")]
    assert candidates._topics(split_query("element 設定")[0]) == [  # pylint: disable=protected-access
        "element setting", "element configuration"]
    assert not candidates._topics(split_query("element 1024 setting")[0])  # pylint: disable=protected-access


def test_fusion_ranks_agreement_first_and_hits_skip_vectors(topics: SpecIndex, tmp_path: Path,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    """After No match, a clause found by words and vectors outranks one found once; after hits no model runs."""
    calls: list[str] = []

    def fake_search(db: Path, query: str, doc_id: str = "", top: int = 5) -> list[vectors.VectorHit]:
        """Record the call; return the general rule second."""
        calls.append(f"{db}|{query}|{doc_id}|{top}")
        return [(ZZ, "clause", "8.1", 0.9), (ZZ, "clause", "4.1", 0.8)]

    monkeypatch.setenv(vectors.VECTOR_DIR_ENV, str(tmp_path / "vec"))
    monkeypatch.setattr(vectors, "vector_search", fake_search)
    found = find_candidates(topics, "元件設定規則 element setting", None, 3)
    assert found is not None and calls
    # 4.1: words, topic and vectors; 7.1: words (one condition left out) and topic; 8.1: vectors only
    assert [item.hit.ref for item in found.items] == ["4.1", "7.1", "8.1"]
    assert found.items[0].basis.startswith("has: ")  # the basis of the first list that found it
    assert len({item.hit.ref for item in found.items}) == len(found.items) <= 3
    calls.clear()
    search_text(topics, "change element configuration XYZ", None, 3, None, True)
    assert not calls


def test_short_topics_count_a_clause_once(topics: SpecIndex, monkeypatch: pytest.MonkeyPatch) -> None:
    """Topics that find the same clause list it once, at its first place, so fusion counts it once per list; topic
    building stops at MAX_TOPICS."""
    general = SearchHit(ZZ, "clause", "4.1", "Element setting", "")
    special = SearchHit(ZZ, "clause", "7.1", "Training procedure 1", "")
    phrases: list[str] = []

    def same_clause(fts: str, doc_id: str = "", limit: int = 5) -> list[SearchHit]:
        """Every topic finds the general clause, except the last one."""
        phrases.append(fts)
        return [special if fts == '"element configuration"' else general][:limit] if doc_id == ZZ else []

    monkeypatch.setattr(topics, "match", same_clause)
    monkeypatch.setattr(candidates, "MAX_TOPICS", 3)
    conditions = split_query("XYZ element setting")[0]
    found = candidates._topic_candidates(topics, ZZ, conditions)  # pylint: disable=protected-access
    assert phrases == ['"XYZ element"', '"element setting"', '"element configuration"']  # stopped at 3
    assert [(item.hit.ref, item.basis) for item in found] == [("4.1", 'short topic: "XYZ element"'),
                                                              ("7.1", 'short topic: "element configuration"')]
    words = [candidates.Candidate(special, "has: words")]
    fused = candidates._fuse([words, found], set(), 5)  # pylint: disable=protected-access
    assert [item.hit.ref for item in fused] == ["7.1", "4.1"]  # 7.1 in two lists outranks 4.1 found twice in one
