"""Loose candidates after a search (CLI search and MCP search_spec both call search_text()).

The exact search runs first and its answer is kept unchanged. Only when known terms are expanded (CLI without
--strict, MCP expand true) and on the first page, a separate candidate section may follow it: at most
min(limit, 5) clauses or tables, without a cursor, each with what it was found by. They are leads, not evidence: they
may ignore conditions of the question, and only the clause or table read with get_clause / get_table can support an
answer. After No match the section always follows (steps 1-4). After hits it follows only for a long query (at least
TOPIC_MIN_STRONG strong conditions) and holds only short-topic candidates (step 2) not on the page of hits, so a
long question whose words all occur in a special case still shows the general clause on its short topic; no vectors
are searched then.

1. Word candidates. The query is split into known terms (search_terms.json), Chinese words, a standard named in the
   query ("11be", "802.11be-2024") and other words. Chinese words of VOCABULARY become the standard's English
   wording; other Chinese text cannot be searched and is listed as not searched. A named standard becomes the spec
   filter when spec is not given and the query names exactly one imported standard (named_documents(): "11b" or
   "11ax" is the base standard, "11be" the amendment, a standard not imported is reported, never replaced by
   another: when no standard the query names is imported, nothing is searched, by words or vectors; "11Mbps",
   "11ms", "11dB" stay words). Then, in order, until there are enough candidates: every
   searchable condition; only the strong ones (numbers, single letters, common English words and general words such
   as "power" left out); for a query with Chinese text, the strong conditions with one left out (at most
   MAX_RELAXED searches, MAX_LOOSE candidates). An English-only query keeps every word (only a named standard is
   changed into the spec filter). Numbers and single letters never stand alone in a search.
2. Short-topic candidates. Two adjacent conditions with English wording (at least one strong, no numbers) make a
   short topic searched as one phrase ("antenna configuration"), also with TOPIC_VARIANTS wording ("antenna
   setting"); the best hit of each topic, at most MAX_TOPICS searches.
3. Vector candidates, only after No match and only when IEEE80211_SPEC_VECTOR_DIR is set (see vectors.py). When the
   vectors cannot be used the section says why, and the other candidates are still given.
4. The lists are fused by reciprocal rank (a candidate found several ways ranks higher; ties keep words, then
   topics, then vectors), without repeats, cut to the quota; each keeps the basis of its first list.
"""
from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

from ieee80211_spec import terms, vectors
from ieee80211_spec.render import render_search
from ieee80211_spec.store import SearchHit, SpecError, SpecIndex, search_query

MAX_CANDIDATES = 5
MAX_LOOSE = 2
# Chinese words (Traditional and Simplified) -> the standard's English wording; strong = specific enough to keep
# when other conditions are left out. General vocabulary only: no question, clause or answer is encoded here.
VOCABULARY: tuple[tuple[tuple[str, ...], tuple[str, ...], bool], ...] = (
    (("前導碼", "前導", "前导码", "前导"), ("preamble",), True),
    (("調變", "調製", "调制"), ("modulation",), True),
    (("編碼率", "碼率", "编码率", "码率"), ("coding rate",), True),
    (("頻寬", "帶寬", "带宽"), ("bandwidth",), True),
    (("頻道間隔", "通道間隔", "信道间隔"), ("channel spacing",), True),
    (("頻道", "通道", "信道"), ("channel",), False),
    (("頻段", "频段"), ("band",), False),
    (("中心頻率", "中心频率"), ("center frequency",), True),
    (("發射功率", "傳輸功率", "輸出功率", "发射功率", "输出功率"), ("transmit power",), True),
    (("發射功率控制", "传输功率控制"), ("transmit power control", "TPC"), True),
    (("功率",), ("power",), False),
    (("接收機", "接收器", "接收端", "接收机"), ("receiver",), True),
    (("發射機", "發射器", "發送端", "发射机"), ("transmitter",), True),
    (("發射", "發送", "傳輸", "发射", "传输"), ("transmit",), False),
    (("接收",), ("receive", "receiver"), False),
    (("鄰道抑制", "相鄰頻道抑制", "相邻信道抑制"), ("adjacent channel rejection",), True),
    (("非相鄰頻道抑制", "非相邻信道抑制"), ("nonadjacent channel rejection",), True),
    (("最大輸入", "最大输入"), ("maximum input level",), True),
    (("封包錯誤率", "錯包率", "誤包率", "丟包率", "误包率"), ("packet error rate", "PER"), True),
    (("靈敏度", "灵敏度"), ("sensitivity",), True),
    (("遮罩", "模板"), ("mask",), True),
    (("容差", "容限"), ("tolerance",), True),
    (("誤差", "误差"), ("error",), False),
    (("打洞", "打孔", "穿孔"), ("punctured", "puncturing"), True),
    (("資源單元", "资源单元"), ("resource unit", "RU"), True),
    (("空間串流", "空間流", "空间流"), ("spatial stream", "spatial streams"), True),
    (("保護間隔", "保护间隔"), ("guard interval",), True),
    (("子載波", "副載波", "子载波"), ("subcarrier", "subcarriers"), True),
    (("導頻", "导频"), ("pilot", "pilots"), True),
    (("星座",), ("constellation",), True),
    (("頻譜平坦度", "頻率平坦度", "频谱平坦度"), ("spectral flatness",), True),
    (("載波洩漏", "載波泄漏", "载波泄漏"), ("center frequency leakage", "carrier leakage"), True),
    (("頻偏", "頻率偏移", "频偏", "频率偏移"), ("frequency offset",), True),
    (("相位雜訊", "相位噪聲", "相位噪声"), ("phase noise",), True),
    (("雜散", "杂散"), ("spurious",), True),
    (("干擾", "干扰"), ("interference",), True),
    (("時脈", "時鐘", "时钟"), ("clock",), True),
    (("天線", "天线"), ("antenna",), True),
    (("波束成形", "波束賦形", "波束赋形"), ("beamforming",), True),
    (("多使用者", "多用戶", "多用户"), ("multi user", "MU"), True),
    (("單使用者", "單用戶", "单用户"), ("single user", "SU"), True),
    (("正交分頻多工", "正交頻分複用", "正交频分复用"), ("OFDM",), True),
    (("動態頻率選擇", "雷達偵測", "动态频率选择", "雷达检测"), ("dynamic frequency selection", "DFS"), True),
    (("多鏈路", "多連結", "多链路"), ("multi link", "MLO"), True),
    (("目標喚醒時間", "目标唤醒时间"), ("target wake time", "TWT"), True),
    (("聚合",), ("aggregation",), True),
    (("退避",), ("backoff",), True),
    (("競爭視窗", "競爭窗口", "竞争窗口"), ("contention window",), True),
    (("省電", "省电"), ("power save",), True),
    (("掃描", "扫描"), ("scanning", "scan"), True),
    (("認證", "认证"), ("authentication",), True),
    (("加密",), ("encryption",), True),
    (("關聯", "关联"), ("association",), True),
    (("訊框", "幀", "帧"), ("frame",), False),
    (("封包", "數據包", "数据包"), ("PPDU",), False),
    (("欄位", "字段"), ("field",), False),
    (("訊號", "信號", "信号"), ("signal",), False),
    (("量測", "測量", "测量"), ("measurement", "measured"), False),
    (("平均",), ("average", "averaged"), False),
    (("最大", "最高"), ("maximum",), False),
    (("最小", "最低"), ("minimum",), False),
    (("溫度", "温度"), ("temperature",), False),
    (("短前導碼", "短前導", "短前导码"), ("short preamble",), True),
    (("長前導碼", "長前導", "长前导码"), ("long preamble",), True),
    (("資料速率", "數據速率", "傳輸速率", "数据速率", "传输速率"), ("data rate",), True),
    (("速率",), ("rate",), False),
    (("振幅漂移", "幅度漂移"), ("amplitude drift",), True),
    (("補償", "补偿"), ("compensation",), False),
    (("操作類別", "操作类别", "工作類別"), ("operating class", "operating classes"), True),
    (("美國", "美国"), ("United States",), True),
    (("歐洲", "欧洲"), ("Europe",), True),
    (("日本",), ("Japan",), True),
    (("中國", "中国"), ("China",), True),
    (("鄰道", "相鄰頻道", "相邻信道", "邻道"), ("adjacent channel",), True),
    (("訊號太弱", "信號太弱", "訊號弱", "信號弱", "信号太弱", "收不到"), ("minimum input", "sensitivity"), True),
    (("錯包", "掉包", "丟包", "误包"), ("packet error rate", "PER"), True),
    (("載波", "载波"), ("carrier",), False),
    (("頻率", "频率"), ("frequency",), False),
    (("輸入", "输入"), ("input",), False),
    (("輸出", "输出"), ("output",), False),
    (("位元", "比特"), ("bit", "bits"), False),
    (("設定", "設置", "配置", "设定", "设置"), ("setting", "configuration"), False),
    (("改變", "變更", "更改", "切換", "改变", "变更", "切换"), ("change", "changed"), False),
    (("期間", "過程中", "期间", "过程中"), ("during",), False),
    (("例外", "除外"), ("except", "exception"), False),
)
# English wording of the same general meaning, used only to rewrite short topics (step 2): the standard often titles
# the general rule with one word ("Antenna setting") where a question uses another ("antenna configuration").
TOPIC_VARIANTS = {"configuration": ("setting",), "setting": ("configuration",), "settings": ("setting",),
                  "configurations": ("configuration",), "changed": ("change",), "changes": ("change",),
                  "changing": ("change",), "requirements": ("requirement",), "rules": ("rule",),
                  "transmission": ("transmit",), "reception": ("receive",)}
MAX_TOPICS = 6  # fixed limit of short-topic searches per query
TOPIC_MIN_STRONG = 3  # strong conditions a query with hits needs before short topics are searched
RANK_OFFSET = 60  # reciprocal rank fusion: score 1 / (RANK_OFFSET + rank) per list
_WORDING = {alias: (english, strong) for aliases, english, strong in VOCABULARY for alias in aliases}
_VOCABULARY_PATTERN = re.compile("|".join(re.escape(alias) for alias in sorted(_WORDING, key=lambda a: (-len(a), a))))
_CJK = re.compile(f"[{terms.CJK}]")
AMENDMENT = re.compile(r"11([a-z]{1,2}|[A-Z]{1,2})")  # "11be", "11BE"; not "11Mb" or "11dB" (units)
# Lower-case unit-like letters after 11 ("11ms", "11us", "11db"): a standard only right after "802" ("802.11s").
UNIT_CODES = {"s", "ms", "us", "ns", "ps", "m", "mm", "cm", "km", "w", "mw", "kw", "v", "mv", "db", "mb", "kb",
              "gb", "hz", "k", "g"}
YEAR = re.compile(r"199[7-9]|20[0-4]\d")  # 802.11 editions since 1997; not 2048 or 4096
# Standard names typed in a query, as split_query() keeps them: "11be", "11be-2024", "802.11", "802.11-2024", "2024".
STANDARD_NAME = re.compile(r"(?:802\.)?11([a-z]{0,2})(?:-(\d{4}))?|(\d{4})")
# Imported designations: "IEEE Std 802.11-2024" (code ""), "IEEE Std 802.11be-2024" (code "be").
DOC_NAME = re.compile(r"802\.11([a-z]{0,3})-(\d{4})")
# Amendments rolled into the base standard 802.11 (802.11-2020 and 802.11-2024): named alone, they mean the base
# standard unless that amendment itself is imported. Any other amendment (be, bn, ...) means only itself.
BASE_CODES = {"", "a", "b", "d", "e", "g", "h", "i", "j", "k", "n", "p", "r", "s", "u", "v", "w", "y", "z", "aa",
              "ac", "ad", "ae", "af", "ah", "ai", "aj", "ak", "aq", "ax"}
MAX_RELAXED = 6  # fixed limit of searches with one more condition left out (MAX_LOOSE candidates in all)
WIFI_GENERATIONS = {"4": "HT", "5": "VHT", "6": "HE", "7": "EHT"}
WEAK_WORDS = {"a", "an", "and", "are", "for", "how", "in", "is", "of", "on", "or", "the", "to", "what", "which",
              "with"}
Key = tuple[str, str, str]


@dataclass(frozen=True)
class Condition:
    """One searchable condition of the query.

    Attributes:
        label: As shown to the reader ("前導碼->preamble", "EHT").
        fts: FTS5 text (quoted words or an OR group).
        strong: Kept when weak conditions are left out.
        wordings: English wordings usable in a short topic; empty for known terms, numbers and single letters.
    """

    label: str
    fts: str
    strong: bool
    wordings: tuple[str, ...] = ()


@dataclass(frozen=True)
class Candidate:
    """One loose candidate and what it was found by (the words it has, or the vector score)."""

    hit: SearchHit
    basis: str


@dataclass(frozen=True)
class Candidates:
    """The candidate section: candidates, best first, and notes on what was not searched or not available."""

    items: tuple[Candidate, ...]
    notes: tuple[str, ...]


def _choice(wordings: tuple[str, ...]) -> str:
    """Return an FTS5 choice of English wordings, each a phrase."""
    phrases = ['"' + " ".join(re.findall(r"\w+", text)) + '"' for text in wordings]
    return phrases[0] if len(phrases) == 1 else "(" + " OR ".join(phrases) + ")"


def _chinese(text: str, conditions: list[Condition], dropped: list[str]) -> None:
    """Turn a run of Chinese characters into conditions (VOCABULARY), longest word first; record unknown text."""
    position = 0
    for match in _VOCABULARY_PATTERN.finditer(text):
        if match.start() > position:
            dropped.append(text[position:match.start()])
        english, strong = _WORDING[match.group()]
        conditions.append(Condition(f"{match.group()}->{' | '.join(english)}", _choice(english), strong, english))
        position = match.end()
    if position < len(text):
        dropped.append(text[position:])


def _amendment(text: str, after_802: bool) -> str | None:
    """Return the amendment code of a word such as "11be" (lower case), or None when it is not a standard's name."""
    match = AMENDMENT.fullmatch(text)
    if not match:
        return None
    code = match.group(1).lower()
    return code if after_802 or code not in UNIT_CODES else None


def split_query(query: str) -> tuple[list[Condition], list[str], list[str]]:
    """Split a query into searchable conditions, Chinese text that cannot be searched, and named standards.

    Args:
        query: Search text as typed.

    Returns:
        (conditions in query order without repeats, unsearchable Chinese text, standard names: "11be",
        "11be-2024", "802.11", "802.11-2024" or a year alone such as "2024"; amendment codes in lower case).

    Raises:
        terms.TermsError: When the term file cannot be used.
    """
    pieces = _pieces(query)
    words = [text if part is None else "" for text, part in pieces] + ["", ""]
    conditions: list[Condition] = []
    dropped: list[str] = []
    standards: list[str] = []
    number = 0
    while number < len(pieces):
        (text, part), lower, following = pieces[number], words[number].lower(), words[number + 1]
        generation = following if lower == "wifi" else words[number + 2] if (lower, following.lower()) == (
            "wi", "fi") else ""
        after_802 = number > 0 and words[number - 1] == "802"
        code = _amendment(text, after_802) if part is None else None
        number += 1
        if part is not None:
            conditions.append(Condition(text, part.fts, True))
        elif _CJK.match(text):
            _chinese(text, conditions, dropped)
        elif lower == "802" and (following == "11" or _amendment(following, True) is not None):
            continue  # "802" of "802.11be" or "802.11-2024": the standard's name follows
        elif code is not None or (lower == "11" and after_802) or YEAR.fullmatch(text):
            name = text if YEAR.fullmatch(text) else "802.11" if code is None else f"11{code}"
            if not YEAR.fullmatch(text) and YEAR.fullmatch(following):
                name, number = f"{name}-{following}", number + 1
            standards.append(name)
        elif generation in WIFI_GENERATIONS:  # "Wi-Fi 7", "wifi 6": the PHY's name
            number += 1 if lower == "wifi" else 2
            conditions.append(Condition(f"Wi-Fi {generation}->{WIFI_GENERATIONS[generation]}",
                                        f'"{WIFI_GENERATIONS[generation]}"', True, (WIFI_GENERATIONS[generation],)))
        else:
            strong = re.search(r"[^\W\d_]", text) is not None and len(text) > 1 and lower not in WEAK_WORDS
            conditions.append(Condition(text, f'"{text}"', strong, (text,) if strong else ()))
    return _first_of_each(conditions), dropped, standards


def _pieces(query: str) -> list[tuple[str, terms.QueryPart | None]]:
    """Return the known terms of a query and its other words, these split into CJK runs and letter / digit runs."""
    pieces: list[tuple[str, terms.QueryPart | None]] = []
    for query_part in terms.query_parts(query):
        pieces += ([(query_part.text, query_part)] if query_part.term
                   else [(piece, None) for piece in terms.ALIAS_PART.findall(query_part.text)])
    return pieces


def _first_of_each(conditions: list[Condition]) -> list[Condition]:
    """Drop conditions that repeat an earlier one's FTS5 text ("前導碼 preamble" searches preamble once)."""
    seen: set[str] = set()
    unique: list[Condition] = []
    for condition in conditions:
        if condition.fts not in seen:
            seen.add(condition.fts)
            unique.append(condition)
    return unique


def named_documents(name: str, doc_ids: list[str]) -> list[str]:
    """Return the imported standards a standard name typed in a query stands for (see split_query()).

    An amendment code means that amendment ("11be" -> 802.11be-2024, "11bn" -> nothing until it is imported); a code
    of BASE_CODES means the base standard unless that amendment itself is imported; "802.11" the base standard; a year
    every standard of that year. A year after the name must match.
    """
    match = STANDARD_NAME.fullmatch(name)
    if not match:
        return []
    code, year, alone = match.groups()
    parsed = [(doc_id, DOC_NAME.search(doc_id)) for doc_id in doc_ids]
    if alone:
        return [doc_id for doc_id, found in parsed if found and found.group(2) == alone]
    dated = [(doc_id, found.group(1)) for doc_id, found in parsed if found and year in (None, found.group(2))]
    exact = [doc_id for doc_id, doc_code in dated if doc_code == code]
    return exact or [doc_id for doc_id, doc_code in dated if doc_code == "" and code in BASE_CODES]


def _scope(index: SpecIndex, spec: str | None, standards: list[str], notes: list[str]) -> str | None:
    """Return the standard to search: spec, else the one standard named in the query; note what was done.

    Returns:
        The full designation, "" for all standards, or None when the query names standards and none of them is
        imported (then nothing is searched: no other standard may stand in for them).

    Raises:
        SpecError: When spec names no imported standard or several.
    """
    if spec:
        doc_id = index.resolve_doc_id(spec)
        notes += [f"Standard named in the query ({name}) not searched as words; spec restricts to {doc_id}."
                  for name in standards]
        return doc_id
    doc_ids = [info.doc_id for info in index.list_specs()]
    found: dict[str, str] = {}
    imported_any = False
    for name in standards:
        matched = named_documents(name, doc_ids)
        imported_any = imported_any or bool(matched)
        if not matched:
            notes.append(f"Standard named in the query ({name}) is not imported; not used (no other standard is "
                         "searched in its place).")
        elif len(matched) > 1:
            notes.append(f"Standard named in the query ({name}) fits several imported standards; not used.")
        else:
            found.setdefault(matched[0], name)
    if standards and not imported_any:
        return None  # the notes say why; the section then says "No candidates found."
    if len(found) == 1:
        doc_id, name = next(iter(found.items()))
        notes.append(f"Standard named in the query used as the spec filter: {name} -> {doc_id}.")
        return doc_id
    if found:
        notes.append(f"The query names several standards ({', '.join(found)}); all imported standards searched.")
    return ""


def _basis(used: list[Condition], unused: list[Condition]) -> str:
    """Describe what a word candidate was found by."""
    text = "has: " + ", ".join(condition.label for condition in used)
    return text + ("; not required: " + ", ".join(c.label for c in unused) if unused else "")


def _searches(query: str, conditions: list[Condition]) -> Iterator[tuple[bool, list[Condition], list[Condition]]]:
    """Yield the searches to try, strictest first: (loose, required, left out); see the module description. At most
    MAX_RELAXED loose searches, made only while candidates are missing, so a long query costs at most MAX_RELAXED
    searches more, not one per word."""
    strong = [condition for condition in conditions if condition.strong]
    weak = [condition for condition in conditions if not condition.strong]
    if not strong:  # numbers, single letters and general words alone find anything
        return
    yield False, conditions, []
    if not _CJK.search(query):
        return
    if weak:
        yield False, strong, weak
    if len(strong) > 1:
        for left in strong[::-1][:MAX_RELAXED]:
            yield True, [condition for condition in strong if condition is not left], [left, *weak]


def _word_candidates(index: SpecIndex, query: str, scope: tuple[str, str], conditions: list[Condition],
                     quota: int) -> list[Candidate]:
    """Search the conditions in turn until there are quota candidates; loose searches add MAX_LOOSE in all.

    scope is (standard searched, standard of the exact search): the exact search is not repeated.
    """
    original = search_query(query, True)[0]
    found: list[Candidate] = []
    seen: set[Key] = set()
    loose_found = 0
    for loose, used, unused in _searches(query, conditions):
        if len(found) >= quota or (loose and loose_found >= MAX_LOOSE):
            break
        fts = " AND ".join(condition.fts for condition in used)
        if (fts, scope[0]) == (original, scope[1]):
            continue
        for hit in index.match(fts, scope[0], quota):
            if (hit.doc_id, hit.kind, hit.ref) not in seen and len(found) < quota and loose_found < MAX_LOOSE:
                seen.add((hit.doc_id, hit.kind, hit.ref))
                found.append(Candidate(hit, _basis(used, unused)))
                loose_found += loose
    return found


def _title(index: SpecIndex, doc_id: str, kind: str, ref: str) -> str:
    """Return the title of a clause or table ("" when the index no longer has it)."""
    try:
        return (index.get_clause(doc_id, ref) if kind == "clause" else index.get_table(doc_id, ref)).title
    except SpecError:
        return ""


def _topics(conditions: list[Condition]) -> list[str]:
    """Return the short topics of a query: adjacent conditions with English wording (one strong at least), each as
    typed, then with TOPIC_VARIANTS wording; without repeats, at most MAX_TOPICS (stops once there are enough)."""
    topics: list[str] = []
    for first, second in zip(conditions, conditions[1:]):
        if not (first.wordings and second.wordings and (first.strong or second.strong)):
            continue
        sides = [[*condition.wordings, *(variant for wording in condition.wordings
                                         for variant in TOPIC_VARIANTS.get(wording.lower(), ()))]
                 for condition in (first, second)]
        for left in sides[0]:
            for right in sides[1]:
                topic = f"{left} {right}"
                if topic.lower() not in (known.lower() for known in topics):
                    topics.append(topic)
                    if len(topics) == MAX_TOPICS:
                        return topics
    return topics


def _topic_candidates(index: SpecIndex, doc_id: str, conditions: list[Condition]) -> list[Candidate]:
    """Return the best hit of each short topic (see _topics()), searched as one phrase in doc_id ("" = all); a
    clause or table found by several topics is listed once, at its first place, so the list counts it once."""
    found: list[Candidate] = []
    seen: set[Key] = set()
    for topic in _topics(conditions):
        phrase = '"' + " ".join(re.findall(r"\w+", topic)) + '"'
        for hit in index.match(phrase, doc_id, 1):
            if (hit.doc_id, hit.kind, hit.ref) not in seen:
                seen.add((hit.doc_id, hit.kind, hit.ref))
                found.append(Candidate(hit, f'short topic: "{topic}"'))
    return found


def _vector_candidates(index: SpecIndex, query: str, doc_id: str, places: int,
                       notes: list[str]) -> list[Candidate]:
    """Return up to places vector candidates, best first; note a failure instead of raising it."""
    try:
        hits = vectors.vector_search(index.db_path, query, doc_id, places)
    except vectors.VectorUnavailable as error:
        notes.append(f"Meaning-based candidates not available: {error}.")
        return []
    except Exception as error:  # pylint: disable=broad-exception-caught
        # A failing optional model must not break the search: report the error type only (no query text).
        notes.append(f"Meaning-based candidates failed ({type(error).__name__}).")
        return []
    return [Candidate(SearchHit(hit_doc, kind, ref, _title(index, hit_doc, kind, ref), ""),
                      f"similar meaning (vector score {score:.3f}); no word checked")
            for hit_doc, kind, ref, score in (hits or [])[:places]]


def _fuse(lists: list[list[Candidate]], skip: set[Key], quota: int) -> list[Candidate]:
    """Fuse candidate lists by reciprocal rank, without repeats or keys in skip, best first, at most quota.

    A candidate in several lists adds 1 / (RANK_OFFSET + rank) for each; ties keep the order of first appearance,
    lists taken in the given order. A candidate keeps its basis from the first list that has it.
    """
    scores: dict[Key, float] = {}
    first: dict[Key, Candidate] = {}
    for found in lists:
        for rank, item in enumerate(found, start=1):
            key = (item.hit.doc_id, item.hit.kind, item.hit.ref)
            if key not in skip:
                scores[key] = scores.get(key, 0.0) + 1.0 / (RANK_OFFSET + rank)
                first.setdefault(key, item)
    order = {key: number for number, key in enumerate(first)}
    return [first[key] for key in sorted(first, key=lambda key: (-scores[key], order[key]))][:quota]


def find_candidates(index: SpecIndex, query: str, spec: str | None, limit: int,
                    shown: tuple[SearchHit, ...] = ()) -> Candidates | None:
    """Return loose candidates for a query (see the module description).

    Args:
        index: The index.
        query: Search text as typed.
        spec: Standard given with the search, or None.
        limit: Page size of the search; at most min(limit, MAX_CANDIDATES) candidates.
        shown: The exact search's first page of hits; empty after No match. With hits, only short-topic
            candidates of a long query that are not among them are given, and no vectors are searched.

    Returns:
        The candidates and notes, or None when there is nothing to say.

    Raises:
        SpecError: When spec names no imported standard, or the index or term file cannot be read.
    """
    quota = max(1, min(limit, MAX_CANDIDATES))
    try:
        conditions, dropped, standards = split_query(query)
    except terms.TermsError as error:
        raise SpecError(f"The search term file {terms.TERMS_FILE} {error}.") from None
    if shown:
        if sum(condition.strong for condition in conditions) < TOPIC_MIN_STRONG:
            return None
        notes: list[str] = []
        doc_id = _scope(index, spec, standards, notes)
        skip = {(hit.doc_id, hit.kind, hit.ref) for hit in shown}
        found = [] if doc_id is None else _fuse([_topic_candidates(index, doc_id, conditions)], skip, quota)
        return Candidates(tuple(found), tuple(notes)) if found else None
    notes = [f"Not searched (no known English wording): {' '.join(dropped)}"] if dropped else []
    doc_id = _scope(index, spec, standards, notes)
    if doc_id is None:  # only standards that are not imported: no word or vector search at all
        return Candidates((), tuple(notes))
    lists = [_word_candidates(index, query, (doc_id, doc_id if spec else ""), conditions, quota),
             _topic_candidates(index, doc_id, conditions)]
    if vectors.vector_dir() is not None:
        lists.append(_vector_candidates(index, query, doc_id, quota, notes))
    found = _fuse(lists, set(), quota)
    return Candidates(tuple(found), tuple(notes)) if found or notes else None


def search_text(index: SpecIndex, query: str, spec: str | None, limit: int, cursor: str | None,
                expand: bool) -> str:
    """Run a search and render it, with loose candidates after its first page (expand only; see find_candidates()).

    Args:
        index: The index.
        query: Search text as typed.
        spec: Restrict to one standard, or None.
        limit: Hits per page.
        cursor: Cursor of the previous page, or None.
        expand: Expand known terms and give candidates; False searches the words as typed only.

    Returns:
        The rendered answer (CLI and MCP print the same text).

    Raises:
        SpecError: See SpecIndex.search() and find_candidates().
    """
    page = index.search(query, spec, limit, cursor, expand=expand)
    found = find_candidates(index, query, spec, limit, tuple(page.hits)) if expand and not cursor else None
    return render_search(page, found)
