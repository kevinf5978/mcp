"""Search term expansion: Chinese words, abbreviations and common English searched in the standard's own wording.

search_terms.json (UTF-8, next to this module) lists terms. A term has aliases (what users type) and search phrases
(how the standard writes it). expand_query() finds the aliases in a query, longest first. Each alias found becomes one
required group, "the alias as typed OR any search phrase"; every other word stays required exactly as typed. The
expanded search therefore finds every hit of the strict search for the same words (the alias as typed is one of the
choices) plus the clauses written in the standard's wording. Search phrases are not expanded again, so an expansion
cannot repeat without end, and nothing from the file or the query becomes FTS5 syntax: only the words are kept.

Matching an alias: letters and digits match whole words in any letter case ("evm" matches EVM, "EVMs" does not).
Chinese also matches inside longer Chinese text, which is written without spaces. Between the parts of an alias any
spaces or punctuation are accepted, and none are needed next to Chinese ("EVM限制" matches the alias "EVM 限制").
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

TERMS_FILE = Path(__file__).with_name("search_terms.json")
TERMS_FORMAT = "ieee80211-spec search terms 1"
ROOT_FIELDS = {"format", "about", "terms"}
TERM_FIELDS = {"id", "aliases", "search", "note"}
# Chinese, Japanese and Korean characters (kana, CJK ideographs, Hangul): written without spaces between words.
CJK = "".join(f"{chr(low)}-{chr(high)}" for low, high in (
    (0x3040, 0x30FF), (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF), (0xAC00, 0xD7AF)))
# Parts of an alias: a run of CJK characters, or a run of letters and digits.
ALIAS_PART = re.compile(f"[{CJK}]+|[^\\W_{CJK}]+")
# A word character that is not CJK: an alias starting or ending with a letter or digit must not touch one.
OTHER_WORD_CHAR = f"[^\\W{CJK}]"
# Words as the strict search splits them (store.build_fts_query()).
FTS_WORD = re.compile(r"\w+")


class TermsError(Exception):
    """The search term file cannot be read or is not valid. The message names the place in the file, not its text."""


@dataclass(frozen=True)
class Expansion:
    """A query with its known terms expanded.

    Attributes:
        fts_query: FTS5 query text.
        notes: One line per alias found ("typed -> choice | choice ..."), then the other words, kept as typed.
    """

    fts_query: str
    notes: tuple[str, ...]


@dataclass(frozen=True)
class QueryPart:
    """One part of a query, in query order: a known term (alias found) or one other word.

    Attributes:
        text: The alias or word as typed.
        fts: FTS5 text of the part: the term's group of choices, or the quoted word.
        term: True for a known term.
        note: For a term, "typed -> choice | choice ..."; "" for a word.
    """

    text: str
    fts: str
    term: bool
    note: str = ""


@dataclass(frozen=True)
class CompiledTerms:
    """The checked term file.

    Attributes:
        pattern: Matches any alias (longest first at one place), case-insensitively; group n is aliases[n - 1].
        aliases: Alias keys (alias_key()), in group order.
        phrases: Search phrases (as words) of each alias, in group order.
    """

    pattern: re.Pattern[str]
    aliases: tuple[tuple[str, ...], ...]
    phrases: tuple[tuple[tuple[str, ...], ...], ...]


_CACHE: dict[tuple[str, int, int], CompiledTerms] = {}


def _is_cjk(char: str) -> bool:
    """Tell whether a character is a CJK character (see CJK).

    Args:
        char: One character.

    Returns:
        True for a CJK character.
    """
    return re.fullmatch(f"[{CJK}]", char) is not None


def alias_key(text: str) -> tuple[str, ...]:
    """Return the key of an alias (to find aliases given twice): its parts in lower case.

    Args:
        text: Alias.

    Returns:
        Lower-case parts, empty when the text has no letter, digit or CJK character.
    """
    return tuple(part.lower() for part in ALIAS_PART.findall(text))


def _alias_pattern(parts: tuple[str, ...]) -> str:
    """Return the regular expression matching one alias in a query (see the module description).

    Args:
        parts: The alias's key (alias_key()).

    Returns:
        Pattern text, to be compiled case-insensitively.
    """
    pattern = re.escape(parts[0])
    for before, part in zip(parts, parts[1:]):
        letters_on_both_sides = not _is_cjk(before[-1]) and not _is_cjk(part[0])
        pattern += (r"[\W_]+" if letters_on_both_sides else r"[\W_]*") + re.escape(part)
    if not _is_cjk(parts[0][0]):
        pattern = f"(?<!{OTHER_WORD_CHAR})" + pattern
    if not _is_cjk(parts[-1][-1]):
        pattern += f"(?!{OTHER_WORD_CHAR})"
    return pattern


def _texts(entry: dict[str, Any], key: str, where: str) -> list[str]:
    """Return a term's non-empty list of non-empty strings.

    Args:
        entry: One term of the file.
        key: "aliases" or "search".
        where: Place of the term in the file, for the error message.

    Returns:
        The strings.

    Raises:
        TermsError: When the list is missing, empty or holds something else.
    """
    values = entry.get(key)
    if not isinstance(values, list) or not values:
        raise TermsError(f'{where}."{key}" must be a non-empty list of strings')
    for number, value in enumerate(values):
        if not isinstance(value, str) or not value.strip():
            raise TermsError(f'{where}."{key}"[{number}] must be a non-empty string')
    return values


def _check_term(entry: Any, where: str, ids: set[str]) -> tuple[list[tuple[str, ...]], tuple[tuple[str, ...], ...]]:
    """Check one term of the file and record its id.

    Args:
        entry: The term as parsed.
        where: Place of the term in the file, for error messages.
        ids: Ids of the earlier terms; this term's id is added.

    Returns:
        (alias keys, search phrases as words).

    Raises:
        TermsError: For unknown or missing keys, empty texts, a repeated id, an alias without letters, digits or CJK
            characters, or a search phrase without words.
    """
    if not isinstance(entry, dict):
        raise TermsError(f"{where} must be an object")
    if set(entry) - TERM_FIELDS:
        raise TermsError(f"{where} has an unknown key; allowed: {sorted(TERM_FIELDS)}")
    term_id = entry.get("id")
    if not isinstance(term_id, str) or not term_id.strip():
        raise TermsError(f'{where}."id" must be a non-empty string')
    if term_id in ids:
        raise TermsError(f'{where}."id" repeats the id of an earlier term')
    ids.add(term_id)
    if not isinstance(entry.get("note", ""), str):
        raise TermsError(f'{where}."note" must be a string')
    search = [tuple(FTS_WORD.findall(text)) for text in _texts(entry, "search", where)]
    if not all(search):
        raise TermsError(f'{where}."search"[{search.index(())}] has no word')
    keys = [alias_key(alias) for alias in _texts(entry, "aliases", where)]
    if not all(keys):
        raise TermsError(f'{where}."aliases"[{keys.index(())}] has no letter, digit or Chinese character')
    return keys, tuple(search)


def _compile(data: Any) -> CompiledTerms:
    """Check the term file's content and compile it.

    Args:
        data: Parsed JSON.

    Returns:
        The compiled terms.

    Raises:
        TermsError: For a wrong format or unknown top-level keys, an invalid term (see _check_term()) or an alias
            given twice.
    """
    if not isinstance(data, dict) or data.get("format") != TERMS_FORMAT:
        raise TermsError(f'must be an object with "format": "{TERMS_FORMAT}"')
    if set(data) - ROOT_FIELDS:
        raise TermsError(f"has an unknown top-level key; allowed: {sorted(ROOT_FIELDS)}")
    entries = data.get("terms")
    if not isinstance(entries, list) or not entries:
        raise TermsError('"terms" must be a non-empty list')
    ids: set[str] = set()
    phrases: dict[tuple[str, ...], tuple[tuple[str, ...], ...]] = {}
    for number, entry in enumerate(entries):
        keys, search = _check_term(entry, f"terms[{number}]", ids)
        for index, key in enumerate(keys):
            if key in phrases:
                raise TermsError(f'terms[{number}]."aliases"[{index}] is already an alias (letter case, spaces and '
                                 "punctuation do not count); an alias may belong to one term only")
            phrases[key] = search
    # Longest alias first, so that at one place the longest alias wins ("EVM 限制" over "EVM").
    ordered = tuple(sorted(phrases, key=lambda parts: (-len("".join(parts)), parts)))
    # One group per alias: the match tells which alias it is without parsing the matched text again (letter case
    # folding and optional spaces can make that text differ from the alias).
    pattern = re.compile("|".join(f"({_alias_pattern(parts)})" for parts in ordered), re.IGNORECASE)
    return CompiledTerms(pattern, ordered, tuple(phrases[parts] for parts in ordered))


def load_terms(path: Path | None = None) -> CompiledTerms:
    """Read and check the term file; it is read again when it changes (size or modification time).

    Args:
        path: Term file, or None for search_terms.json next to this module.

    Returns:
        The compiled terms.

    Raises:
        TermsError: When the file cannot be read, is not UTF-8 JSON or is not valid (see _compile()).
    """
    path = path or TERMS_FILE
    try:
        stat = path.stat()
        key = (str(path), stat.st_mtime_ns, stat.st_size)
        if key in _CACHE:
            return _CACHE[key]
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise TermsError(f"cannot be read ({type(error).__name__})") from None
    except UnicodeDecodeError:
        raise TermsError("is not UTF-8 text") from None
    except json.JSONDecodeError as error:
        raise TermsError(f"is not valid JSON (line {error.lineno}, column {error.colno})") from None
    compiled = _compile(data)
    _CACHE.clear()
    _CACHE[key] = compiled
    return compiled


def _choice(words: tuple[str, ...], typed: bool) -> str:
    """Return one FTS5 choice of a group.

    Args:
        words: Words of the choice (\\w+ runs: no quotes or operators).
        typed: True for the alias as typed (every word required, as the strict search does), False for a search
            phrase (the words next to each other).

    Returns:
        FTS5 query text.
    """
    if typed and len(words) > 1:
        return "(" + " AND ".join(f'"{word}"' for word in words) + ")"
    return '"' + " ".join(words) + '"'


def query_parts(query: str, path: Path | None = None) -> list[QueryPart]:
    """Split a query into its known terms and its other words, in query order (see the module description).

    Args:
        query: Search text as typed.
        path: Term file, or None for search_terms.json next to this module.

    Returns:
        The parts; words are split as the strict search splits them.

    Raises:
        TermsError: When the term file cannot be used (see load_terms()).
    """
    terms = load_terms(path)
    parts: list[QueryPart] = []
    position = 0
    for match in terms.pattern.finditer(query):
        parts += [QueryPart(word, f'"{word}"', False) for word in FTS_WORD.findall(query[position:match.start()])]
        choices = [tuple(FTS_WORD.findall(match.group()))]
        for phrase in terms.phrases[(match.lastindex or 1) - 1]:
            if [word.lower() for word in phrase] not in [[word.lower() for word in choice] for choice in choices]:
                choices.append(phrase)
        alternatives = [_choice(choice, number == 0) for number, choice in enumerate(choices)]
        typed = " ".join(match.group().split())
        group = alternatives[0] if len(alternatives) == 1 else "(" + " OR ".join(alternatives) + ")"
        parts.append(QueryPart(typed, group, True, f"{typed} -> " + " | ".join(" ".join(c) for c in choices)))
        position = match.end()
    parts += [QueryPart(word, f'"{word}"', False) for word in FTS_WORD.findall(query[position:])]
    return parts


def expand_query(query: str, path: Path | None = None) -> Expansion | None:
    """Expand the known terms of a query (see the module description).

    Args:
        query: Search text as typed.
        path: Term file, or None for search_terms.json next to this module.

    Returns:
        The expanded query, or None when the query holds no alias (then search it strictly: same query, same cursor).

    Raises:
        TermsError: When the term file cannot be used (see load_terms()).
    """
    parts = query_parts(query, path)
    if not any(part.term for part in parts):
        return None
    notes = [part.note for part in parts if part.term]
    kept = [part.text for part in parts if not part.term]
    if kept:
        notes.append("required as typed: " + " ".join(kept))
    return Expansion(" AND ".join(part.fts for part in parts), tuple(notes))
