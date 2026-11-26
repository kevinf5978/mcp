"""Validate and export the IEEE 802.11 limits dataset (schema 0.2, see docs/LIMITS_JSON_SCHEMA_0_2.md).

Source layout (in the repository, numbers and references only, no standard text):
- ``limits/dataset.json``: file-level fields except ``records`` and ``release_status``.
- ``limits/records/*.json``: each file is a JSON array of records.
- ``limits/coverage.json``: the required items, independent of the records:
  ``{"items": [{"id", "standard", "metric", "applies_to"}, ...], "excluded": [{"item", "reason"}, ...]}``.

Verification records live outside the repository (``<data folder>/verification/<verification_id>.json``) and hold no
standard text. Each one is bound to the SHA-256 of the record content (``record_sha256``) and to the SHA-256 of every
source document the record cites, so editing a record or replacing a cited PDF invalidates the old verification.

Checks run in order: structure and contract rules first; only a structurally valid dataset is checked against its
verification records and the coverage list. Every problem found at a stage is reported together. ``export_dataset``
writes the dataset atomically; a release export refuses to write while any problem or coverage gap exists, and a
failed export leaves an existing output file untouched.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ieee80211_spec.store import SpecError

SCHEMA_VERSION = "0.2"
STANDARDS = ("11ac", "11ax", "11be")
REASONS = ("source_row_missing", "dependency_unavailable", "not_yet_verified", "source_ambiguous")
ROLES = ("limit", "condition", "exception", "not_applicable_basis")
BANDWIDTHS_MHZ = (20, 40, 80, 160, 320)
PPDU_FORMATS = ("VHT", "NON_HT_DUP", "HE_SU", "HE_ER_SU", "HE_MU", "HE_TB", "EHT_MU", "EHT_TB", "NON_HT_TB_RESPONSE")
NON_HT_RATES_MBPS = (6, 9, 12, 18, 24, 36, 48, 54)
# Query ru_tones per standard: HE RUs (27.3.2.2); EHT RUs incl. 4x996 + MRUs (11be 36.3.2.1-36.3.2.2.3); VHT none
RU_TONES = {"11ax": (26, 52, 106, 242, 484, 996, 1992),
            "11be": (26, 52, 78, 106, 132, 242, 484, 726, 996, 1480, 1722, 1992, 2476, 2988, 3472, 3984)}
POWER_INPUTS = ("p_max_mcs0_dbm", "p_max_mcs7_dbm", "tb_min_tx_power_threshold")
RECORD_FIELDS = {"id", "standard", "metric", "applies_to", "test_conditions", "limit", "status", "reason", "evaluation",
                 "requirement_level", "interpretation", "source_refs", "verification_id", "summary"}
SOURCE_REF_FIELDS = {"role", "doc_id", "clause", "table", "figure", "equation", "locator", "pdf_pages", "printed_pages"}
RECORD_ID = re.compile(r"^[0-9a-z][0-9a-z._+-]*$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
VERIFICATION_RESULTS = ("confirmed", "difference", "unresolved")
FIXED_PER_THRESHOLD = {"value": 10, "unit": "%", "operator": "lt"}
FIXED_POWER_WINDOW = {"min": "tb_min_tx_power_threshold", "max": "p_max_mcs7_dbm",
                      "min_inclusive": True, "max_inclusive": False}

# metric -> (allowed requirement kinds, unit, fixed reference or None). "any_of" groups are checked per requirement.
METRIC_RULES: dict[str, tuple[tuple[str, ...], str | None, float | None]] = {
    "evm": (("max",), "dB", None),
    "center_freq_tolerance": (("abs_max",), "ppm", 0),
    "symbol_clock_tolerance": (("abs_max",), "ppm", 0),
    "spectral_mask": (("mask",), None, None),
    "min_sensitivity": (("max",), "dBm", None),
    "tb_residual_cfo": (("abs_max",), "Hz", 0),
    "tb_start_time": (("abs_max",), "us", 16),
    "tb_abs_power_accuracy": (("abs_max",), "dB", 0),
    "tb_rssi_accuracy": (("abs_max",), "dB", 0),
    "tb_rel_power_accuracy": (("abs_max",), "dB", 0),
    "tb_min_tx_power": (("max_of",), "dBm", None),
    "tb_low_power_evm": (("max",), "dB", None),
    "tb_unoccupied_evm": (("equation_ref",), None, None),
    "tb_field_power_ratio": (("max",), "dB", None),
}

Check = Callable[[Any], bool]


def _is_number(value: Any) -> bool:
    """Return True for finite int / float values (booleans, NaN and infinity excluded)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_int(value: Any) -> bool:
    """Return True for int values (booleans excluded)."""
    return isinstance(value, int) and not isinstance(value, bool)


def _is_bool(value: Any) -> bool:
    """Return True for booleans."""
    return isinstance(value, bool)


def _is_text(value: Any) -> bool:
    """Return True for non-empty strings."""
    return isinstance(value, str) and bool(value)


def _one_of(*allowed: Any) -> Check:
    """Return a check for a value equal to one of ``allowed`` (no hashing, so any JSON value is safe)."""
    return lambda value: any(value == option and type(value) is type(option) for option in allowed)


def _list_of(check: Check) -> Check:
    """Return a check for a non-empty list whose elements all pass ``check``."""
    return lambda value: isinstance(value, list) and bool(value) and all(check(item) for item in value)


def _closed(value: Any, required: set[str], optional: frozenset[str] = frozenset()) -> bool:
    """Return True for a dict holding all ``required`` keys and nothing outside ``required | optional``."""
    return isinstance(value, dict) and required <= set(value) <= required | optional


def _ru_range(value: Any) -> bool:
    """Check a ``ru_tones`` range object: {"min": int, "max": int, "max_inclusive": bool}."""
    return (_closed(value, {"min", "max", "max_inclusive"}) and _is_int(value["min"]) and _is_int(value["max"])
            and _is_bool(value["max_inclusive"]) and value["min"] <= value["max"])


def _level_range(value: Any) -> bool:
    """Check ``{"min": number, "max": number}`` with min <= max."""
    return _closed(value, {"min", "max"}) and _is_number(value["min"]) and _is_number(value["max"]) \
        and value["min"] <= value["max"]


def _fixed(expected: dict[str, Any]) -> Check:
    """Return a check for an object equal to ``expected`` with matching types (booleans must be booleans)."""

    def check(value: Any) -> bool:
        """Compare key by key: bools by identity of type, numbers as finite numbers, the rest by equality."""
        if not _closed(value, set(expected)):
            return False
        for key, wanted in expected.items():
            got = value[key]
            if isinstance(wanted, bool):
                matches = _is_bool(got) and got == wanted
            elif isinstance(wanted, (int, float)):
                matches = _is_number(got) and got == wanted
            else:
                matches = got == wanted
            if not matches:
                return False
        return True

    return check


APPLIES_TO: dict[str, Check] = {
    "band_ghz": _list_of(_one_of(2.4, 5, 6)),
    "bandwidth_mhz": _list_of(_one_of(*BANDWIDTHS_MHZ)),
    "segments": _one_of("contiguous", "80+80"),
    "segment_peaks": _one_of("equal", "unequal"),
    "ppdu_format": _list_of(_one_of(*PPDU_FORMATS)),
    "mcs": _list_of(lambda item: _is_int(item) and 0 <= item <= 15),
    "non_ht_rate_mbps": _list_of(_one_of(*NON_HT_RATES_MBPS)),
    "dcm": _is_bool,
    "nss": _list_of(lambda item: _is_int(item) and 1 <= item <= 16),
    "tx_power_case": _one_of("above_mcs7_max", "at_or_below_mcs7_max"),
    "device_class": _one_of("A", "B"),
    "ru_tones": _ru_range,
    "puncturing": _is_bool,
}
TEST_CONDITIONS: dict[str, Check] = {
    "per_threshold": _fixed(FIXED_PER_THRESHOLD),
    "psdu_octets": lambda value: _is_int(value) and value > 0,
    "coding": _one_of("BCC", "LDPC"),
    "gi_us": _is_number,
    "stbc": _is_bool,
    "rbw_khz": _is_number,
    "vbw_khz": _is_number,
    "channel": _one_of("AWGN"),
    "rx_level_dbm": _is_number,
    "rx_level_range_dbm": _level_range,
    "statistic": _fixed({"type": "ccdf", "percent": 10}),
    "measure_from": _one_of("after_HE_SIG_A", "after_U_SIG", "after_L_STF"),
    "temperature": _one_of("room"),
    "measured_at": _one_of("antenna_connector", "per_receive_antenna"),
    "regulatory": _one_of("noncontiguous_80p80_allowed"),
    "tx_power_window": _fixed(FIXED_POWER_WINDOW),
}


@dataclass
class _Problems:
    """Collects validation problems with the location they belong to."""

    items: list[str]

    def add(self, where: str, message: str) -> None:
        """Record one problem.

        Args:
            where: Record id or file-level location.
            message: What is wrong.
        """
        self.items.append(f"{where}: {message}")


def _check_object(problems: _Problems, where: str, name: str, value: Any, allowed: dict[str, Check]) -> None:
    """Check a closed object: only listed keys, each with a valid value.

    Args:
        problems: Problem collector.
        where: Record id for messages.
        name: Field name (``applies_to`` / ``test_conditions``).
        value: The object.
        allowed: Allowed keys and their value checks.
    """
    if not isinstance(value, dict):
        problems.add(where, f"{name} must be an object")
        return
    for key, item in value.items():
        if key not in allowed:
            problems.add(where, f"{name}.{key} is not a schema {SCHEMA_VERSION} field")
        elif not allowed[key](item):
            problems.add(where, f"{name}.{key} has an invalid value {item!r}")


def _point(point: Any) -> tuple[Any, Any]:
    """Return (offset, dbr) of a mask breakpoint written as {"offset_mhz", "dbr"} or [offset, dbr]."""
    if _closed(point, {"offset_mhz", "dbr"}):
        return point["offset_mhz"], point["dbr"]
    if isinstance(point, list) and len(point) == 2:
        return point[0], point[1]
    return None, None


def _check_points(problems: _Problems, where: str, points: Any, allow_m: bool) -> None:
    """Check mask breakpoints are well formed, at most 0 dBr, and increase in offset.

    Args:
        problems: Problem collector.
        where: Record id for messages.
        points: The breakpoints.
        allow_m: True when an offset may be the symbol "M/2" (EHT puncturing edge / non-edge cases).
    """
    if not isinstance(points, list) or not points:
        problems.add(where, "mask points must be a non-empty list")
        return
    last_offset: float | None = None
    for point in points:
        offset, dbr = _point(point)
        if not (_is_number(offset) or (allow_m and offset == "M/2")) or not _is_number(dbr) or dbr > 0:
            problems.add(where, f"invalid mask point {point!r}")
            continue
        if _is_number(offset):
            if offset < 0 or (last_offset is not None and offset <= last_offset):
                problems.add(where, "mask point offsets must be non-negative and increase")
            last_offset = float(offset)


def _check_absolute_limit(problems: _Problems, where: str, value: Any) -> None:
    """Check a mask's absolute limit object."""
    if not (_closed(value, {"value", "unit", "from_offset_mhz", "from_inclusive"}) and _is_number(value["value"])
            and value["unit"] == "dBm/MHz" and _is_number(value["from_offset_mhz"]) and value["from_offset_mhz"] >= 0
            and _is_bool(value["from_inclusive"])):
        problems.add(where, "absolute_limit needs value, unit dBm/MHz, from_offset_mhz >= 0 and from_inclusive")


MASK_FIELDS = {
    "plain": {"id", "kind", "algorithm", "points", "absolute_limit"},
    "he_puncture": {"id", "kind", "algorithm", "points", "absolute_limit"},
    "80p80": {"id", "kind", "algorithm", "points", "absolute_limit", "zero_rule"},
    "eht_puncture": {"id", "kind", "algorithm", "base_points", "cases", "absolute_limit"},
}
EHT_CASE_M = {"edge": "occupied_span", "non_edge_ge40": "adjacent_contiguous_occupied", "non_edge_20": None}


def _check_mask(problems: _Problems, where: str, requirement: dict[str, Any]) -> None:
    """Check one mask requirement: closed fields per algorithm, points, absolute limit and EHT cases."""
    algorithm = requirement.get("algorithm")
    fields = MASK_FIELDS.get(algorithm) if isinstance(algorithm, str) else None
    if fields is None:
        problems.add(where, f"unknown mask algorithm {algorithm!r}")
        return
    if set(requirement) != fields:
        problems.add(where, f"{algorithm} mask needs exactly the fields {sorted(fields)}")
    _check_absolute_limit(problems, where, requirement.get("absolute_limit"))
    if algorithm != "eht_puncture":
        _check_points(problems, where, requirement.get("points"), allow_m=False)
        if algorithm == "80p80" and not _is_bool(requirement.get("zero_rule")):
            problems.add(where, "80p80 mask needs zero_rule true / false")
        return
    _check_points(problems, where, requirement.get("base_points"), allow_m=False)
    cases = requirement.get("cases")
    if not isinstance(cases, dict) or not _closed(cases, set(EHT_CASE_M)):
        problems.add(where, "eht_puncture needs exactly the cases edge, non_edge_ge40 and non_edge_20")
        return
    for name, expected_m in EHT_CASE_M.items():
        case = cases[name]
        expected_fields = {"points", "M"} if expected_m else {"points"}
        if not _closed(case, expected_fields) or (expected_m and case.get("M") != expected_m):
            problems.add(where, f"case {name} needs exactly {sorted(expected_fields)}" +
                         (f" with M = {expected_m!r}" if expected_m else ""))
            continue
        _check_points(problems, where, case["points"], allow_m=expected_m is not None)


def _check_simple(problems: _Problems, where: str, requirement: dict[str, Any]) -> None:
    """Check ``max`` and ``abs_max`` requirements (closed fields, finite numbers)."""
    kind = requirement["kind"]
    fields = {"id", "kind", "value", "unit"} | ({"reference"} if kind == "abs_max" else set())
    if not _closed(requirement, fields, frozenset({"when"})):
        problems.add(where, f"{kind} needs exactly {sorted(fields)} (and optionally when)")
    if not _is_number(requirement.get("value")) or not isinstance(requirement.get("unit"), str):
        problems.add(where, f"{kind} needs a finite numeric value and a unit")
    if kind == "abs_max" and not _is_number(requirement.get("reference")):
        problems.add(where, "abs_max needs a finite numeric reference")


def _check_max_of(problems: _Problems, where: str, requirement: dict[str, Any]) -> None:
    """Check a ``max_of`` requirement (TB minimum transmit power)."""
    terms = requirement.get("terms")
    valid_terms = isinstance(terms, list) and bool(terms) and all(
        (_closed(term, {"input", "offset_db"}) and _one_of(*POWER_INPUTS)(term["input"])
         and _is_number(term["offset_db"]))
        or (_closed(term, {"value_dbm"}) and _is_number(term["value_dbm"]))
        for term in terms)
    if (not _closed(requirement, {"id", "kind", "unit", "terms", "compare"}) or requirement.get("unit") != "dBm"
            or not valid_terms
            or requirement.get("compare") != {"measured": "min_achievable_tx_power_per_chain_dbm", "operator": "le"}):
        problems.add(where, "max_of needs exactly id, kind, unit dBm, input / value_dbm terms and the fixed compare")


def _check_equation_ref(problems: _Problems, where: str, requirement: dict[str, Any]) -> None:
    """Check an ``equation_ref`` requirement (equation numbers and typed, enumerated parameters)."""
    if not _closed(requirement, {"id", "kind", "equations"}, frozenset({"parameters"})):
        problems.add(where, "equation_ref needs exactly id, kind, equations (and optionally parameters)")
    if not _list_of(_is_text)(requirement.get("equations")):
        problems.add(where, "equation_ref needs a list of equation numbers")
    parameters = requirement.get("parameters", {})
    valid = isinstance(parameters, dict) and set(parameters) <= {"floor_db", "r_by_ru_tones"}
    if valid and "floor_db" in parameters:
        valid = _is_number(parameters["floor_db"])
    if valid and "r_by_ru_tones" in parameters:
        table = parameters["r_by_ru_tones"]
        valid = isinstance(table, dict) and bool(table) and all(
            key.isdigit() and _is_int(value) and value > 0 for key, value in table.items())
    if not valid:
        problems.add(where, "equation_ref parameters: floor_db must be a number, r_by_ru_tones a {tones: int} map")


KIND_CHECKS: dict[str, Callable[[_Problems, str, dict[str, Any]], None]] = {
    "max": _check_simple,
    "abs_max": _check_simple,
    "max_of": _check_max_of,
    "mask": _check_mask,
    "equation_ref": _check_equation_ref,
}


def _fixed_when(value: Any) -> bool:
    """Check a ``when`` object: exactly {"amplitude_drift_compensation": bool}."""
    return _closed(value, {"amplitude_drift_compensation"}) and _is_bool(value["amplitude_drift_compensation"])


def _requirements_of(limit: Any) -> list[dict[str, Any]]:
    """Return the requirement objects of a limit (any_of / all_of flattened), skipping malformed parts.

    Args:
        limit: A record's limit.

    Returns:
        Requirement dicts in order.
    """
    if not isinstance(limit, dict):
        return []
    if limit.get("kind") != "any_of":
        return [limit]
    options = limit.get("options")
    if not isinstance(options, list):
        return []
    groups = [option.get("all_of") for option in options if isinstance(option, dict)]
    return [item for group in groups if isinstance(group, list) for item in group if isinstance(item, dict)]


def _check_requirement(problems: _Problems, where: str, requirement: Any, seen_ids: set[str]) -> dict[str, Any] | None:
    """Check one requirement (id, ``when``, kind-specific fields) and return it when its kind is known.

    Args:
        problems: Problem collector.
        where: Record id for messages.
        requirement: The requirement object.
        seen_ids: Requirement ids already used in this record (updated).

    Returns:
        The requirement, or None when it is not an object or the kind is unknown.
    """
    if not isinstance(requirement, dict):
        problems.add(where, "a requirement must be an object")
        return None
    requirement_id, kind = requirement.get("id"), requirement.get("kind")
    if not isinstance(requirement_id, str) or not requirement_id or requirement_id in seen_ids:
        problems.add(where, f"requirement id {requirement_id!r} missing or repeated")
    else:
        seen_ids.add(requirement_id)
    if "when" in requirement and not _fixed_when(requirement["when"]):
        problems.add(where, "when must be {\"amplitude_drift_compensation\": true / false} (or be left out)")
    checker = KIND_CHECKS.get(kind) if isinstance(kind, str) else None
    if checker is None:
        problems.add(where, f"unknown requirement kind {kind!r}")
        return None
    checker(problems, where, requirement)
    return requirement


def _check_limit(problems: _Problems, where: str, limit: Any) -> list[dict[str, Any]]:
    """Check a record's limit (a single requirement or a two-level any_of / all_of) and return its requirements.

    Args:
        problems: Problem collector.
        where: Record id for messages.
        limit: The limit object.

    Returns:
        The requirements whose kind is known.
    """
    seen: set[str] = set()
    if not (isinstance(limit, dict) and limit.get("kind") == "any_of"):
        requirement = _check_requirement(problems, where, limit, seen)
        return [requirement] if requirement else []
    if set(limit) != {"kind", "options"} or not isinstance(limit["options"], list) or not limit["options"]:
        problems.add(where, "any_of needs exactly kind and a non-empty options list")
        return []
    requirements = []
    for option in limit["options"]:
        group = option["all_of"] if _closed(option, {"all_of"}) else None
        if not isinstance(group, list) or not group:
            problems.add(where, "each any_of option must be {\"all_of\": [requirement, ...]} and not empty")
            continue
        for item in group:
            if isinstance(item, dict) and item.get("kind") == "any_of":
                problems.add(where, "any_of cannot be nested")
                continue
            requirement = _check_requirement(problems, where, item, seen)
            if requirement:
                requirements.append(requirement)
    return requirements


def _check_source_refs(problems: _Problems, where: str, refs: Any, doc_ids: set[str]) -> tuple[set[str], set[str]]:
    """Check source references.

    Args:
        problems: Problem collector.
        where: Record id for messages.
        refs: The ``source_refs`` list.
        doc_ids: Designations listed in the dataset's ``sources``.

    Returns:
        (roles used, doc_ids cited).
    """
    roles: set[str] = set()
    cited: set[str] = set()
    if not isinstance(refs, list) or not refs:
        problems.add(where, "source_refs must be a non-empty list")
        return roles, cited
    for ref in refs:
        if not _closed(ref, {"role", "doc_id", "clause", "locator", "pdf_pages", "printed_pages"},
                       frozenset({"table", "figure", "equation"})):
            problems.add(where, f"source_ref needs role, doc_id, clause, locator, pdf_pages, printed_pages "
                                f"and at most one of table / figure / equation; got {ref!r}")
            continue
        if _one_of(*ROLES)(ref["role"]):
            roles.add(ref["role"])
        else:
            problems.add(where, f"source_ref role {ref['role']!r} is not one of {list(ROLES)}")
        if isinstance(ref["doc_id"], str) and ref["doc_id"] in doc_ids:
            cited.add(ref["doc_id"])
        else:
            problems.add(where, f"source_ref doc_id {ref['doc_id']!r} is not listed in sources")
        if not _is_text(ref["clause"]) or not _is_text(ref["locator"]):
            problems.add(where, "source_ref clause and locator must be non-empty text")
        if sum(key in ref for key in ("table", "figure", "equation")) > 1 or not all(
                _is_text(ref[key]) for key in ("table", "figure", "equation") if key in ref):
            problems.add(where, "source_ref may name only one of table / figure / equation, as text")
        pdf_pages, printed = ref["pdf_pages"], ref["printed_pages"]
        if (not _list_of(lambda page: _is_int(page) and page >= 1)(pdf_pages) or not isinstance(printed, list)
                or len(printed) != len(pdf_pages)
                or not all(page is None or _is_text(page) or (_is_int(page) and page >= 1) for page in printed)):
            problems.add(where, "source_ref needs pdf_pages (1-based) and printed_pages (text, int or null) "
                                "of the same length")
    return roles, cited


def _check_verified(problems: _Problems, where: str, record: dict[str, Any], _roles: set[str]) -> None:
    """Check the fields a ``verified`` record must and must not have, and its metric's limit form."""
    for key in ("limit", "evaluation", "requirement_level", "verification_id"):
        if key not in record:
            problems.add(where, f"verified record needs {key}")
    if "reason" in record:
        problems.add(where, "verified record must not have reason")
    if not _one_of("automatic", "manual_required")(record.get("evaluation")):
        problems.add(where, "evaluation must be automatic or manual_required")
    if not _one_of("shall", "should")(record.get("requirement_level")):
        problems.add(where, "requirement_level must be shall or should")
    if "limit" not in record:
        return
    requirements = _check_limit(problems, where, record["limit"])
    metric = record.get("metric")
    rule = METRIC_RULES.get(metric) if isinstance(metric, str) else None
    if rule is None:
        return
    kinds, unit, reference = rule
    for requirement in requirements:
        if requirement["kind"] not in kinds:
            problems.add(where, f"{record['metric']} limits must use {list(kinds)}, not {requirement['kind']!r}")
            continue
        if unit is not None and requirement.get("unit") != unit:
            problems.add(where, f"{record['metric']} limits must be in {unit}")
        if reference is not None and requirement.get("reference") != reference:
            problems.add(where, f"{record['metric']} limits must use reference {reference}")
        if requirement["kind"] == "equation_ref" and record.get("evaluation") != "manual_required":
            problems.add(where, "equation_ref records must be manual_required")


def _check_not_applicable(problems: _Problems, where: str, record: dict[str, Any], roles: set[str]) -> None:
    """Check the fields a ``not_applicable`` record must and must not have."""
    for key in ("limit", "reason", "evaluation", "requirement_level"):
        if key in record:
            problems.add(where, f"not_applicable record must not have {key}")
    if "not_applicable_basis" not in roles or not _is_text(record.get("verification_id")):
        problems.add(where, "not_applicable needs a not_applicable_basis source_ref and a verification_id")


def _check_missing_source(problems: _Problems, where: str, record: dict[str, Any], _roles: set[str]) -> None:
    """Check the fields a ``missing_source`` record must and must not have."""
    for key in ("limit", "evaluation", "requirement_level"):
        if key in record:
            problems.add(where, f"missing_source record must not have {key}")
    if not _one_of(*REASONS)(record.get("reason")):
        problems.add(where, f"missing_source needs reason in {list(REASONS)}")
    if record.get("reason") != "not_yet_verified" and not _is_text(record.get("verification_id")):
        problems.add(where, "missing_source needs a verification_id unless the reason is not_yet_verified")


STATUS_CHECKS: dict[str, Callable[[_Problems, str, dict[str, Any], set[str]], None]] = {
    "verified": _check_verified,
    "not_applicable": _check_not_applicable,
    "missing_source": _check_missing_source,
}


def _check_contract_rules(problems: _Problems, where: str, record: dict[str, Any]) -> None:
    """Check the fixed cross-field rules of the contract and the user's decisions (2026-11-25).

    Args:
        problems: Problem collector.
        where: Record id for messages.
        record: A record that already passed the field checks.
    """
    metric, conditions = record.get("metric"), record.get("test_conditions", {})
    if not isinstance(conditions, dict):
        return
    verified = record.get("status") == "verified"
    for name, owner in (("per_threshold", "min_sensitivity"), ("tx_power_window", "tb_low_power_evm")):
        if name in conditions and metric != owner:
            problems.add(where, f"{name} belongs to {owner} records only")
        if verified and metric == owner and name not in conditions:
            problems.add(where, f"a verified {owner} record needs test_conditions.{name}")
    if verified and metric in ("tb_abs_power_accuracy", "tb_rssi_accuracy", "tb_rel_power_accuracy") \
            and conditions.get("temperature") != "room":
        problems.add(where, "TB power / RSSI accuracy is judged at room temperature only (temperature: room)")
    if verified and metric in ("tb_abs_power_accuracy", "tb_rel_power_accuracy") and "interpretation" not in record:
        problems.add(where, "TB power accuracy records apply the user's room-temperature reading: "
                            "interpretation needed")
    if verified and metric == "tb_abs_power_accuracy" and record.get("evaluation") != "manual_required":
        problems.add(where, "tb_abs_power_accuracy must be manual_required (specified transmit power is undefined)")
    for requirement in _requirements_of(record.get("limit")):
        algorithm = requirement.get("algorithm")
        if algorithm in ("eht_puncture", "he_puncture") and "interpretation" not in record:
            problems.add(where, f"{algorithm} masks apply the user's engineering reading: interpretation needed")
        if algorithm == "80p80" and record.get("standard") == "11ac" and (
                record["applies_to"].get("segment_peaks") != "equal" or "interpretation" not in record
                or requirement.get("zero_rule") is not True):
            problems.add(where, "a verified VHT 80+80 mask is only allowed for segment_peaks equal, with zero_rule "
                                "true and the interpretation")


def _check_record(problems: _Problems, record: Any, doc_ids: set[str]) -> None:
    """Check one record's fields, status rules, limit and contract rules.

    Args:
        problems: Problem collector.
        record: The record.
        doc_ids: Designations listed in the dataset's ``sources``.
    """
    if not isinstance(record, dict):
        problems.add("records", f"a record must be an object, got {record!r}")
        return
    record_id = record.get("id")
    where = record_id if isinstance(record_id, str) else "<record without id>"
    if not isinstance(record_id, str) or not RECORD_ID.match(record_id):
        problems.add(where, "id must be lowercase text such as 11ax.evm.su_mu.mcs9")
    for key in sorted(set(record) - RECORD_FIELDS):
        problems.add(where, f"{key} is not a schema {SCHEMA_VERSION} record field")
    if not _one_of(*STANDARDS)(record.get("standard")):
        problems.add(where, f"standard {record.get('standard')!r} is not one of {list(STANDARDS)}")
    if not (isinstance(record.get("metric"), str) and record["metric"] in METRIC_RULES):
        problems.add(where, f"metric {record.get('metric')!r} is not a schema {SCHEMA_VERSION} metric")
    if not _is_text(record.get("summary")):
        problems.add(where, "summary is required")
    if "verification_id" in record and not _is_text(record["verification_id"]):
        problems.add(where, "verification_id must be non-empty text")
    _check_object(problems, where, "applies_to", record.get("applies_to"), APPLIES_TO)
    if "test_conditions" in record:
        _check_object(problems, where, "test_conditions", record["test_conditions"], TEST_CONDITIONS)
    roles, _cited = _check_source_refs(problems, where, record.get("source_refs"), doc_ids)
    interpretation = record.get("interpretation")
    if "interpretation" in record and not (isinstance(interpretation, dict)
                                           and _closed(interpretation, {"rule", "reason", "decided_by", "date"})
                                           and all(_is_text(value) for value in interpretation.values())):
        problems.add(where, "interpretation needs exactly rule, reason, decided_by and date as text")
    status = record.get("status")
    status_check = STATUS_CHECKS.get(status) if isinstance(status, str) else None
    if status_check is None:
        problems.add(where, f"status {status!r} is not verified / not_applicable / missing_source")
        return
    status_check(problems, where, record, roles)
    if isinstance(record.get("applies_to"), dict):
        _check_contract_rules(problems, where, record)


def _check_file_level(problems: _Problems, dataset: dict[str, Any]) -> set[str]:
    """Check the dataset's top-level fields and return the doc_ids listed in ``sources``."""
    allowed = {"schema_version", "dataset_version", "release_status", "sources", "invalid_combinations", "records"}
    for key in sorted(set(dataset) - allowed):
        problems.add("dataset", f"{key} is not a schema {SCHEMA_VERSION} field")
    if dataset.get("schema_version") != SCHEMA_VERSION:
        problems.add("dataset", f"schema_version must be {SCHEMA_VERSION!r}")
    if not _is_text(dataset.get("dataset_version")):
        problems.add("dataset", "dataset_version is required")
    if not _one_of("draft", "released")(dataset.get("release_status")):
        problems.add("dataset", "release_status must be draft or released")
    sources = dataset.get("sources")
    doc_ids: set[str] = set()
    if not isinstance(sources, list) or not sources:
        problems.add("dataset", "sources must be a non-empty list")
        return doc_ids
    for source in sources:
        if not (_closed(source, {"doc_id", "file_sha256", "pages", "corrigenda"}) and _is_text(source["doc_id"])
                and isinstance(source["file_sha256"], str) and SHA256.match(source["file_sha256"])
                and _is_int(source["pages"]) and isinstance(source["corrigenda"], list)):
            problems.add("sources", f"invalid source entry {source!r}")
        elif source["doc_id"] in doc_ids:
            problems.add("sources", f"duplicate doc_id {source['doc_id']!r}")
        else:
            doc_ids.add(source["doc_id"])
    return doc_ids


def _check_invalid_combinations(problems: _Problems, entries: Any, doc_ids: set[str], ids: set[str]) -> None:
    """Check ``invalid_combinations`` entries; their ids join ``ids``.

    Args:
        problems: Problem collector.
        entries: The dataset's invalid_combinations value.
        doc_ids: Designations listed in the dataset's ``sources``.
        ids: Ids seen so far (entry ids are added).
    """
    if not isinstance(entries, list):
        problems.add("dataset", "invalid_combinations must be a list")
        return
    for entry in entries:
        if not _closed(entry, {"id", "standard", "metrics", "applies_to", "source_refs"}) \
                or not isinstance(entry["id"], str):
            problems.add("invalid_combinations",
                         f"entries need exactly id, standard, metrics, applies_to, source_refs; got {entry!r}")
            continue
        where = entry["id"]
        if not RECORD_ID.match(where) or where in ids:
            problems.add(where, "id must be lowercase text and unique")
        ids.add(where)
        if not _one_of(*STANDARDS)(entry["standard"]):
            problems.add(where, "unknown standard")
        metrics = entry["metrics"]
        if not _list_of(_one_of(*METRIC_RULES))(metrics) or len(set(metrics)) != len(metrics):
            problems.add(where, f"metrics must be a non-empty list of distinct metric names: {sorted(METRIC_RULES)}")
        _check_object(problems, where, "applies_to", entry["applies_to"], APPLIES_TO)
        _check_source_refs(problems, where, entry["source_refs"], doc_ids)


def validate_dataset(dataset: Any) -> list[str]:
    """Return every schema 0.2 structure and contract problem in an assembled dataset (empty list = valid).

    Args:
        dataset: The parsed dataset JSON.

    Returns:
        Problem messages "<location>: <what is wrong>".
    """
    if not isinstance(dataset, dict):
        return ["dataset: must be a JSON object"]
    problems = _Problems([])
    doc_ids = _check_file_level(problems, dataset)
    ids: set[str] = set()
    _check_invalid_combinations(problems, dataset.get("invalid_combinations", []), doc_ids, ids)
    records = dataset.get("records")
    if not isinstance(records, list):
        problems.add("dataset", "records must be a list")
        return problems.items
    for record in records:
        record_id = record.get("id") if isinstance(record, dict) else None
        if isinstance(record_id, str):
            if record_id in ids:
                problems.add(record_id, "duplicate id")
            ids.add(record_id)
        _check_record(problems, record, doc_ids)
    return problems.items


def validate_coverage(coverage: Any, release: bool) -> list[str]:
    """Return every problem in the coverage list.

    Args:
        coverage: The parsed coverage list.
        release: True when the coverage list gates a release (an empty item list is then refused).

    Returns:
        Problem messages.
    """
    problems = _Problems([])
    if not _closed(coverage, {"items", "excluded"}):
        return ["coverage: needs exactly items and excluded"]
    items, excluded = coverage["items"], coverage["excluded"]
    if not isinstance(items, list) or (release and not items):
        problems.add("coverage", "items must be a list (non-empty for a release)")
        items = []
    ids: set[str] = set()
    for item in items:
        if not _closed(item, {"id", "standard", "metric", "applies_to"}) or not isinstance(item["id"], str):
            problems.add("coverage", f"items need exactly id, standard, metric, applies_to; got {item!r}")
            continue
        if not RECORD_ID.match(item["id"]) or item["id"] in ids:
            problems.add(item["id"], "coverage id must be lowercase text and unique")
        ids.add(item["id"])
        if not _one_of(*STANDARDS)(item["standard"]) or not (isinstance(item["metric"], str)
                                                             and item["metric"] in METRIC_RULES):
            problems.add(item["id"], "coverage item has an unknown standard or metric")
        _check_object(problems, item["id"], "applies_to", item["applies_to"], APPLIES_TO)
    if not isinstance(excluded, list) or not all(
            _closed(entry, {"item", "reason"}) and _is_text(entry["item"]) and _is_text(entry["reason"])
            for entry in excluded):
        problems.add("coverage", "excluded must be a list of {item, reason} with text values")
    return problems.items


def record_sha256(record: dict[str, Any]) -> str:
    """Return the SHA-256 of a record's content, excluding its verification_id.

    Args:
        record: A dataset record.

    Returns:
        Hex digest of the canonical JSON (sorted keys, compact separators, UTF-8, no NaN).
    """
    content = {key: value for key, value in record.items() if key != "verification_id"}
    canonical = json.dumps(content, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


VERIFICATION_TYPES: dict[str, Check] = {
    "verification_id": _is_text,
    "record_id": _is_text,
    "record_sha256": lambda value: isinstance(value, str) and bool(SHA256.match(value)),
    "dataset_version": _is_text,
    "sources": _list_of(lambda value: _closed(value, {"doc_id", "file_sha256"}) and _is_text(value["doc_id"])
                        and isinstance(value["file_sha256"], str) and bool(SHA256.match(value["file_sha256"]))),
    "locator": _is_text,
    "evidence": lambda value: isinstance(value, list),
    "checked": _list_of(_is_text),
    "result": _one_of(*VERIFICATION_RESULTS),
    "corrections": lambda value: isinstance(value, str),
    "interpretation_ref": lambda value: value is None or _is_text(value),
    "checked_by": _is_text,
    "checked_at": _is_text,
    "method": _is_text,
    "spot_checked_by": lambda value: value is None or _is_text(value),
    "spot_check_result": lambda value: value is None or _is_text(value),
    "draft_from": lambda value: isinstance(value, dict),
}


def _read_verification(path: Path) -> tuple[Any, str | None]:
    """Read one verification record.

    Args:
        path: Verification file.

    Returns:
        (parsed JSON, None) or (None, problem message).
    """
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except FileNotFoundError:
        return None, f"verification record {path} not found"
    except OSError as error:
        return None, f"cannot read verification record {path}: {error.strerror}"
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        return None, f"verification record {path} is not valid JSON ({error})"


def check_verifications(dataset: dict[str, Any], verification_dir: Path) -> list[str]:
    """Check each record's verification: present, typed, confirming, and bound to the record and its sources.

    Must only be called on a dataset that passed ``validate_dataset``.

    Args:
        dataset: The assembled, structurally valid dataset.
        verification_dir: Folder holding ``<verification_id>.json`` files.

    Returns:
        Problem messages (empty when every verification is present and confirms its record).
    """
    problems = []
    source_hashes = {source["doc_id"]: source["file_sha256"] for source in dataset["sources"]}
    for record in dataset["records"]:
        verification_id = record.get("verification_id")
        if verification_id is None:
            continue
        where = f"{record['id']} ({verification_id})"
        verification, error = _read_verification(verification_dir / f"{verification_id}.json")
        if error:
            problems.append(f"{where}: {error}")
            continue
        if not _closed(verification, set(VERIFICATION_TYPES)):
            problems.append(f"{where}: verification record needs exactly {sorted(VERIFICATION_TYPES)}")
            continue
        bad = sorted(key for key, check in VERIFICATION_TYPES.items() if not check(verification[key]))
        if bad:
            problems.append(f"{where}: verification fields with invalid values: {bad}")
            continue
        if verification["verification_id"] != verification_id or verification["record_id"] != record["id"]:
            problems.append(f"{where}: verification belongs to {verification['record_id']} / "
                            f"{verification['verification_id']}")
        if verification["record_sha256"] != record_sha256(record):
            problems.append(f"{where}: record changed after verification (record_sha256 differs); verify it again")
        if verification["result"] != "confirmed":
            problems.append(f"{where}: verification result is {verification['result']!r}, not 'confirmed'")
        cited = {ref["doc_id"] for ref in record["source_refs"]}
        verified_sources = {entry["doc_id"]: entry["file_sha256"] for entry in verification["sources"]}
        if set(verified_sources) != cited or any(source_hashes[doc] != verified_sources[doc] for doc in cited):
            problems.append(f"{where}: verification sources must list exactly the cited documents "
                            f"{sorted(cited)} with the dataset's file_sha256")
    return problems


def coverage_gaps(dataset: dict[str, Any], coverage: dict[str, Any]) -> list[str]:
    """Return coverage items that block a release (call only after both inputs passed validation).

    Args:
        dataset: The assembled dataset.
        coverage: The validated coverage list.

    Returns:
        One message per item that has no record, a record with other conditions, or a record that is neither
        verified nor not_applicable.
    """
    by_id = {record["id"]: record for record in dataset["records"]}
    gaps = []
    for item in coverage["items"]:
        record = by_id.get(item["id"])
        if record is None:
            gaps.append(f"{item['id']}: no record")
            continue
        for key in ("standard", "metric", "applies_to"):
            if record.get(key) != item[key]:
                gaps.append(f"{item['id']}: record {key} differs from the coverage list")
        if record.get("status") not in ("verified", "not_applicable"):
            gaps.append(f"{item['id']}: status {record.get('status')} ({record.get('reason')})")
    return gaps


def _read_json(path: Path, what: str) -> Any:
    """Read a JSON file, turning file and parse errors into SpecError.

    Args:
        path: File to read.
        what: Short description for messages.

    Returns:
        The parsed JSON.

    Raises:
        SpecError: When the file is missing, unreadable or not valid JSON.
    """
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise SpecError(f"Missing {what}: {path}") from error
    except OSError as error:
        raise SpecError(f"Cannot read {what} {path}: {error.strerror}") from error
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise SpecError(f"Invalid JSON in {what} {path}: {error}") from error


def load_sources(limits_dir: Path) -> dict[str, Any]:
    """Assemble the dataset from a limits folder (release_status left out).

    Args:
        limits_dir: Folder holding dataset.json and records/*.json.

    Returns:
        The dataset object with all records, files read in name order.

    Raises:
        SpecError: When a file is missing, unreadable, not valid JSON, or has the wrong top-level type.
    """
    dataset = _read_json(limits_dir / "dataset.json", "limits source file")
    if not isinstance(dataset, dict):
        raise SpecError(f"{limits_dir / 'dataset.json'}: must be a JSON object")
    records: list[Any] = []
    for path in sorted((limits_dir / "records").glob("*.json")):
        content = _read_json(path, "limits record file")
        if not isinstance(content, list):
            raise SpecError(f"{path}: must be a JSON array of records")
        records.extend(content)
    dataset["records"] = records
    return dataset


def load_coverage(coverage_path: Path, release: bool) -> dict[str, Any]:
    """Read and validate the coverage list.

    Args:
        coverage_path: Coverage list file.
        release: True when the list gates a release.

    Returns:
        The coverage object.

    Raises:
        SpecError: When the file cannot be read or the list is invalid.
    """
    coverage = _read_json(coverage_path, "coverage list")
    problems = validate_coverage(coverage, release)
    if problems:
        raise SpecError(f"The coverage list {coverage_path} is invalid:\n" + "\n".join(problems))
    return coverage


def check_sources(limits_dir: Path, coverage_path: Path, verification_dir: Path,
                  release: bool) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """Run all checks in order and return the dataset and its open coverage items.

    Args:
        limits_dir: Folder holding dataset.json and records/*.json.
        coverage_path: Coverage list file.
        verification_dir: Folder holding the verification records.
        release: True when checking for a release.

    Returns:
        (dataset with release_status set, coverage list, coverage gaps).

    Raises:
        SpecError: When the sources, verifications or coverage list are invalid (all problems of the failing
            stage are listed).
    """
    dataset = load_sources(limits_dir)
    dataset["release_status"] = "released" if release else "draft"
    problems = validate_dataset(dataset)
    if not problems:
        problems = check_verifications(dataset, verification_dir)
    if problems:
        raise SpecError(f"{len(problems)} problems in the limits sources; nothing was written:\n" + "\n".join(problems))
    coverage = load_coverage(coverage_path, release)
    return dataset, coverage, coverage_gaps(dataset, coverage)


def export_dataset(limits_dir: Path, coverage_path: Path, verification_dir: Path, output_path: Path,
                   release: bool) -> tuple[int, list[str]]:
    """Validate the sources and write the dataset JSON atomically.

    Args:
        limits_dir: Folder holding dataset.json and records/*.json.
        coverage_path: Coverage list file.
        verification_dir: Folder holding the verification records.
        output_path: Where to write the dataset.
        release: True for ``release_status: "released"`` (any problem or coverage gap stops the export).

    Returns:
        (number of records written, coverage gaps reported for a draft export).

    Raises:
        SpecError: When a check fails, a release export has coverage gaps, or the output cannot be written; an
            existing output file is left unchanged in every case.
    """
    dataset, _coverage, gaps = check_sources(limits_dir, coverage_path, verification_dir, release)
    if release and gaps:
        raise SpecError(f"Release refused: {len(gaps)} coverage items are not verified / not_applicable; "
                        "nothing was written:\n" + "\n".join(gaps))
    temp_path = output_path.with_name(f"{output_path.name}.tmp-{uuid.uuid4().hex}")
    try:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path.write_text(json.dumps(dataset, ensure_ascii=False, indent=1, allow_nan=False), encoding="utf-8")
        os.replace(temp_path, output_path)
    except OSError as error:
        raise SpecError(f"Cannot write {output_path}: {error.strerror}. The existing file was not changed.") from error
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
    return len(dataset["records"]), gaps
