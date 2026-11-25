"""Reference evaluation of a limits dataset (schema 0.1): legality, record selection and three-valued judgement.

This is the executable form of docs/LIMITS_JSON_SCHEMA_0_1.md sections 3-8, used to produce and check the
validation samples. It reads only the dataset JSON; it does not talk to instruments. Scope (stage 1): max, abs_max,
max_of, min_sensitivity single-point rule, any_of / all_of with ``when``, and the ``plain`` mask. Records using the
80p80 / he_puncture / eht_puncture algorithms are reported as ``unsupported`` until stage 2.

Query: ``{"standard", "metric", "conditions": {field: scalar}}`` where fields are the applies_to fields.

Evidence: a list of measurements. Each measurement is an object with
- ``settings``: the test conditions and ``when`` settings it was made with (compared strictly: a boolean condition
  needs a boolean, a number needs a finite number);
- the measured quantities used by the requirement kind: ``value`` (max / abs_max); ``input_dbm`` and ``per_percent``
  (min_sensitivity); the max_of inputs (``p_max_mcs0_dbm`` ...) and ``min_achievable_tx_power_per_chain_dbm``;
  ``reference_dbm_per_mhz`` and ``spectrum`` = [[offset_mhz, dBm/MHz], ...] (mask);
- for range conditions, the actual quantity: ``tx_power_dbm`` with ``tb_min_tx_power_threshold`` and ``p_max_mcs7_dbm``
  (tx_power_window), ``received_power_dbm`` (rx_level_range_dbm).
A measurement is used for a requirement only when it satisfies every test condition of the record and the
requirement's ``when``. Invalid or non-finite quantities are ignored (reported in the details), so they lead to
``unknown`` rather than a verdict. Numbers are compared as decimals of their written form, so decimal limits such as
16 +/- 0.4 us are judged exactly at their end points.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

PASS, FAIL, UNKNOWN = "pass", "fail", "unknown"


@dataclass
class Evaluation:
    """Outcome of evaluating one query.

    Attributes:
        result: pass / fail / unknown, or a selection outcome (invalid_combination, missing_condition, no_record,
            ambiguous) or a record state (missing_source, not_applicable, manual_required, should_not_met, unsupported).
        record_id: Selected record id ("" when none).
        requirements: Result per requirement id.
        details: Intermediate values and reasons, for review.
        missing: Condition fields the query must add (for missing_condition).
    """

    result: str
    record_id: str = ""
    requirements: dict[str, str] = field(default_factory=dict)
    details: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)


def _dec(value: Any) -> Decimal | None:
    """Return a finite, non-boolean number as a Decimal of its written form, or None when it is not one."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return Decimal(value) if isinstance(value, int) else Decimal(repr(value))


def _same(actual: Any, expected: Any) -> bool:
    """Strict equality for settings: booleans only equal booleans, numbers compare as decimals."""
    if isinstance(expected, bool) or isinstance(actual, bool):
        return isinstance(expected, bool) and isinstance(actual, bool) and actual == expected
    if isinstance(expected, (int, float)):
        actual_number, expected_number = _dec(actual), _dec(expected)
        return actual_number is not None and expected_number is not None and actual_number == expected_number
    if isinstance(expected, dict):
        return isinstance(actual, dict) and set(actual) == set(expected) and all(
            _same(actual[key], expected[key]) for key in expected)
    return isinstance(actual, type(expected)) and actual == expected


def _value_matches(expected: Any, actual: Any) -> bool:
    """Tell whether a query value satisfies one applies_to field (list = any of, range object, or equal)."""
    if isinstance(expected, list):
        return any(_same(actual, item) for item in expected)
    if isinstance(expected, dict):  # ru_tones range
        tones = _dec(actual)
        if tones is None:
            return False
        upper_ok = tones <= expected["max"] if expected["max_inclusive"] else tones < expected["max"]
        return expected["min"] <= tones and upper_ok
    return _same(actual, expected)


def _match(applies_to: dict[str, Any], conditions: dict[str, Any]) -> tuple[bool, list[str]]:
    """Compare one applies_to object with the query conditions.

    Returns:
        (False, []) when a provided condition contradicts; (True, missing fields) otherwise.
    """
    missing = []
    for name, expected in applies_to.items():
        if name not in conditions:
            missing.append(name)
        elif not _value_matches(expected, conditions[name]):
            return False, []
    return True, missing


def _check_legality(dataset: dict[str, Any], standard: Any, conditions: dict[str, Any]) -> Evaluation | None:
    """Compare the query with every invalid combination of its standard.

    Args:
        dataset: The dataset.
        standard: The query's standard.
        conditions: The query's conditions.

    Returns:
        invalid_combination when any entry matches fully (whatever the order), missing_condition when entries could
        match but need conditions the query does not give, or None when the combination is legal.
    """
    full_combos, missing_fields = [], set()
    for entry in dataset.get("invalid_combinations", []):
        if entry["standard"] != standard:
            continue
        possible, missing = _match(entry["applies_to"], conditions)
        if possible and not missing:
            full_combos.append(entry["id"])
        elif possible:
            missing_fields.update(missing)
    if full_combos:
        return Evaluation("invalid_combination", details=[f"matches {sorted(full_combos)}"])
    if missing_fields:
        return Evaluation("missing_condition", missing=sorted(missing_fields),
                          details=["legality cannot be decided without these conditions"])
    return None


def select_record(dataset: dict[str, Any], query: dict[str, Any]) -> tuple[Evaluation | None, dict[str, Any] | None]:
    """Check legality and pick the single record that applies to the query.

    A fully matching invalid combination wins over partly matching ones regardless of their order; a candidate record
    that needs a condition the query does not give makes the answer missing_condition, even when another candidate
    matches fully (the stricter record must not be skipped).

    Args:
        dataset: A dataset that passed limits.validate_dataset.
        query: ``{"standard", "metric", "conditions"}``.

    Returns:
        (outcome, None) when no record can be used, or (None, record) for the selected record.
    """
    conditions = query.get("conditions", {})
    if not isinstance(conditions, dict):
        return Evaluation("missing_condition", details=["query conditions must be an object"]), None
    legality = _check_legality(dataset, query.get("standard"), conditions)
    if legality is not None:
        return legality, None
    candidates = [record for record in dataset["records"]
                  if record["standard"] == query.get("standard") and record["metric"] == query.get("metric")]
    full, needing = [], set()
    for record in candidates:
        possible, missing = _match(record["applies_to"], conditions)
        if possible and missing:
            needing.update(missing)
        elif possible:
            full.append(record)
    if needing:
        return Evaluation("missing_condition", missing=sorted(needing),
                          details=["some records need conditions the query does not give"]), None
    if not full:
        return Evaluation("no_record"), None
    if len(full) > 1:
        return Evaluation("ambiguous", details=[record["id"] for record in full]), None
    return None, full[0]


def _condition_met(name: str, expected: Any, measurement: dict[str, Any]) -> bool:
    """Tell whether a measurement satisfies one test condition, checking range conditions numerically."""
    if name == "tx_power_window":
        power = _dec(measurement.get("tx_power_dbm"))
        lower = _dec(measurement.get(expected["min"]))
        upper = _dec(measurement.get(expected["max"]))
        if power is None or lower is None or upper is None:
            return False
        lower_ok = power >= lower if expected["min_inclusive"] else power > lower
        upper_ok = power <= upper if expected["max_inclusive"] else power < upper
        return lower_ok and upper_ok
    if name == "rx_level_range_dbm":
        level = _dec(measurement.get("received_power_dbm"))
        lowest, highest = _dec(expected["min"]), _dec(expected["max"])
        return level is not None and lowest is not None and highest is not None and lowest <= level <= highest
    settings = measurement.get("settings", {})
    return isinstance(settings, dict) and name in settings and _same(settings[name], expected)


def _usable(record: dict[str, Any], requirement: dict[str, Any], measurement: Any) -> bool:
    """Tell whether a measurement was made under the record's test conditions and the requirement's ``when``."""
    if not isinstance(measurement, dict):
        return False
    conditions = dict(record.get("test_conditions", {}))
    if not all(_condition_met(name, expected, measurement) for name, expected in conditions.items()):
        return False
    settings = measurement.get("settings", {})
    when = requirement.get("when", {})
    return isinstance(settings, dict) and all(name in settings and _same(settings[name], value)
                                              for name, value in when.items())


def _combine_outcomes(outcomes: list[str]) -> str:
    """Combine per-measurement outcomes of one requirement: any failure fails, a pass passes, else unknown."""
    if FAIL in outcomes:
        return FAIL
    return PASS if PASS in outcomes else UNKNOWN


def _sensitivity(record: dict[str, Any], requirement: dict[str, Any], measurements: list[dict[str, Any]],
                 details: list[str]) -> str:
    """Judge RX minimum sensitivity from single-point PER measurements (contract section 4)."""
    threshold = _dec(record["test_conditions"]["per_threshold"]["value"])
    limit = _dec(requirement["value"])
    outcomes = []
    for measurement in measurements:
        level, per = _dec(measurement.get("input_dbm")), _dec(measurement.get("per_percent"))
        if level is None or per is None or not Decimal(0) <= per <= Decimal(100) or threshold is None or limit is None:
            details.append(f"{requirement['id']}: ignored invalid PER measurement {measurement!r}")
            continue
        if per < threshold and level <= limit:
            outcomes.append(PASS)
        elif per >= threshold and level == limit:
            outcomes.append(FAIL)
        else:
            outcomes.append(UNKNOWN)
        details.append(f"{requirement['id']}: P={level} dBm, PER={per} % -> {outcomes[-1]}")
    return _combine_outcomes(outcomes)


def _points(requirement: dict[str, Any]) -> list[tuple[Decimal, Decimal]]:
    """Return a mask's breakpoints as decimals."""
    pairs = [(point["offset_mhz"], point["dbr"]) if isinstance(point, dict) else (point[0], point[1])
             for point in requirement["points"]]
    return [(Decimal(repr(offset)) if isinstance(offset, float) else Decimal(offset),
             Decimal(repr(dbr)) if isinstance(dbr, float) else Decimal(dbr)) for offset, dbr in pairs]


def _plain_limit(requirement: dict[str, Any], offset: Decimal, reference: Decimal) -> Decimal:
    """Plain mask limit in dBm/MHz at an absolute offset (decimal arithmetic)."""
    points = _points(requirement)
    if offset < points[0][0]:
        dbr = Decimal(0)
    elif offset >= points[-1][0]:
        dbr = points[-1][1]
    else:
        dbr = points[0][1]
        for (low_offset, low_dbr), (high_offset, high_dbr) in zip(points, points[1:]):
            if low_offset <= offset <= high_offset:
                dbr = low_dbr + (high_dbr - low_dbr) * (offset - low_offset) / (high_offset - low_offset)
                break
    absolute = requirement["absolute_limit"]
    start, value = _dec(absolute["from_offset_mhz"]), _dec(absolute["value"])
    limit = reference + dbr
    if start is None or value is None:
        return limit
    applies = offset >= start if absolute["from_inclusive"] else offset > start
    return max(limit, value) if applies else limit


def plain_mask_limit(requirement: dict[str, Any], offset_mhz: float, reference_dbm_per_mhz: float) -> float:
    """Return the plain mask limit (dBm/MHz) at a frequency offset.

    Args:
        requirement: A ``plain`` mask requirement.
        offset_mhz: Offset from the channel centre (sign ignored, the mask is symmetric).
        reference_dbm_per_mhz: The signal's maximum spectral density, the 0 dBr reference.

    Returns:
        max(interim mask converted to dBm/MHz, absolute limit where it applies).

    Raises:
        ValueError: When the offset or reference is not a finite number.
    """
    offset, reference = _dec(offset_mhz), _dec(reference_dbm_per_mhz)
    if offset is None or reference is None:
        raise ValueError("offset and reference must be finite numbers")
    return float(_plain_limit(requirement, abs(offset), reference))


def _max_of_threshold(requirement: dict[str, Any], measurement: dict[str, Any]) -> Decimal | None:
    """Return the max_of threshold for one measurement, or None when an input quantity is missing or invalid."""
    terms: list[Decimal] = []
    for term in requirement["terms"]:
        if "value_dbm" in term:
            fixed = _dec(term["value_dbm"])
            if fixed is None:
                return None
            terms.append(fixed)
            continue
        value, offset = _dec(measurement.get(term["input"])), _dec(term["offset_db"])
        if value is None or offset is None:
            return None
        terms.append(value + offset)
    return max(terms) if terms else None


def _judge_values(requirement: dict[str, Any], usable: list[dict[str, Any]], details: list[str]) -> str:
    """Judge max / abs_max requirements from the measurements' ``value``."""
    limit = _dec(requirement["value"])
    reference = _dec(requirement.get("reference", 0))
    outcomes = []
    for measurement in usable:
        value = _dec(measurement.get("value"))
        if value is None or limit is None or reference is None:
            details.append(f"{requirement['id']}: ignored invalid value {measurement.get('value')!r}")
            continue
        passed = abs(value - reference) <= limit if requirement["kind"] == "abs_max" else value <= limit
        details.append(f"{requirement['id']}: measured {value} {'|-ref|' if requirement['kind'] == 'abs_max' else ''}"
                       f"<= {limit} {requirement['unit']} -> {'pass' if passed else 'fail'}")
        outcomes.append(PASS if passed else FAIL)
    return _combine_outcomes(outcomes)


def _judge_requirement(record: dict[str, Any], requirement: dict[str, Any], evidence: list[Any],
                       details: list[str]) -> str:
    """Judge one requirement from the usable measurements.

    Returns:
        pass / fail / unknown, or "unsupported" for stage-2 mask algorithms.
    """
    usable = [measurement for measurement in evidence if _usable(record, requirement, measurement)]
    kind = requirement["kind"]
    if record["metric"] == "min_sensitivity":
        return _sensitivity(record, requirement, usable, details)
    if kind in ("max", "abs_max"):
        return _judge_values(requirement, usable, details)
    if kind == "max_of":
        outcomes = []
        for measurement in usable:
            threshold = _max_of_threshold(requirement, measurement)
            measured = _dec(measurement.get(requirement["compare"]["measured"]))
            if threshold is None or measured is None:
                details.append(f"{requirement['id']}: ignored measurement without valid max_of inputs")
                continue
            details.append(f"{requirement['id']}: threshold {threshold} dBm, measured {measured} dBm")
            outcomes.append(PASS if measured <= threshold else FAIL)
        return _combine_outcomes(outcomes)
    if kind == "mask" and requirement["algorithm"] == "plain":
        outcomes = []
        for measurement in usable:
            reference = _dec(measurement.get("reference_dbm_per_mhz"))
            spectrum = measurement.get("spectrum")
            if reference is None or not isinstance(spectrum, list):
                details.append(f"{requirement['id']}: ignored mask measurement without reference or spectrum")
                continue
            for point in spectrum:
                offset = _dec(point[0]) if isinstance(point, list) and len(point) == 2 else None
                level = _dec(point[1]) if offset is not None else None
                if offset is None or level is None:
                    details.append(f"{requirement['id']}: ignored invalid spectrum point {point!r}")
                    continue
                limit = _plain_limit(requirement, abs(offset), reference)
                details.append(f"{requirement['id']}: offset {offset} MHz limit {float(limit):.3f} dBm/MHz, "
                               f"measured {level}")
                outcomes.append(PASS if level <= limit else FAIL)
        return _combine_outcomes(outcomes)
    return "unsupported"


def _combine(values: list[str], mode: str) -> str:
    """Three-valued AND (all_of) / OR (any_of)."""
    if mode == "all":
        if FAIL in values:
            return FAIL
        return PASS if all(value == PASS for value in values) else UNKNOWN
    if PASS in values:
        return PASS
    return FAIL if all(value == FAIL for value in values) else UNKNOWN


def evaluate(dataset: dict[str, Any], query: dict[str, Any], evidence: list[Any]) -> Evaluation:
    """Evaluate a query and its measurements against the dataset.

    Args:
        dataset: A dataset that passed limits.validate_dataset.
        query: ``{"standard", "metric", "conditions"}``.
        evidence: Measurements with their settings (invalid ones are ignored).

    Returns:
        The evaluation with the selected record, per-requirement results and intermediate values.
    """
    outcome, record = select_record(dataset, query)
    if outcome is not None or record is None:
        return outcome or Evaluation("no_record")
    evaluation = Evaluation(UNKNOWN, record_id=record["id"])
    if record["status"] != "verified":
        evaluation.result = record["status"]
        evaluation.details.append(str(record.get("reason", "")))
        return evaluation
    if record["evaluation"] == "manual_required":
        evaluation.result = "manual_required"
        return evaluation
    measurements = evidence if isinstance(evidence, list) else []
    limit = record["limit"]
    if limit.get("kind") == "any_of":
        option_results = []
        for option in limit["options"]:
            group = []
            for requirement in option["all_of"]:
                result = _judge_requirement(record, requirement, measurements, evaluation.details)
                evaluation.requirements[requirement["id"]] = result
                group.append(result)
            option_results.append(_combine(group, "all"))
        result = _combine(option_results, "any")
    else:
        result = _judge_requirement(record, limit, measurements, evaluation.details)
        evaluation.requirements[limit["id"]] = result
    if "unsupported" in evaluation.requirements.values():
        result = "unsupported"
    elif record["requirement_level"] == "should" and result == FAIL:
        result = "should_not_met"
    evaluation.result = result
    return evaluation
