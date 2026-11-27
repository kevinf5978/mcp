"""Reference evaluation of a limits dataset (schema 0.2): legality, record selection and three-valued judgement.

This is the executable form of docs/LIMITS_JSON_SCHEMA_0_2.md sections 3-8, used to produce and check the
validation samples. It reads only the dataset JSON; it does not talk to instruments. It covers max, abs_max, max_of,
the min_sensitivity single-point rule, any_of / all_of with ``when``, and the four mask algorithms (masks.py).

Query: ``{"standard", "metric", "conditions": {field: scalar}}`` where fields are the applies_to fields, plus the mask
geometry the record's algorithm needs:
- ``punctured_mhz`` = [[low, high], ...] relative to the channel centre, on the 20 MHz grid of
  ``conditions.bandwidth_mhz`` (he_puncture / eht_puncture; touching segments are merged into one);
- ``segment_centers_mhz`` = [c1, c2], the two 80 MHz segment centres more than 80 MHz apart (80p80).
Missing or invalid geometry gives missing_condition.

Evidence: a list of measurements. Each measurement is an object with
- ``settings``: the test conditions and ``when`` settings it was made with (compared strictly: a boolean condition
  needs a boolean, a number needs a finite number);
- the measured quantities used by the requirement kind: ``value`` (max / abs_max); ``input_dbm`` and ``per_percent``
  (min_sensitivity); the max_of inputs (``p_max_mcs0_dbm`` ...) and ``min_achievable_tx_power_per_chain_dbm``;
  ``reference_dbm_per_mhz`` and ``spectrum`` = [[frequency_mhz, dBm/MHz], ...] (mask; the frequency is the offset
  from the channel centre, or for 80p80 a frequency in the frame of ``segment_centers_mhz``);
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

from ieee80211_spec import masks
from ieee80211_spec.limits import APPLIES_TO, BANDWIDTHS_MHZ, RU_TONES

PASS, FAIL, UNKNOWN = "pass", "fail", "unknown"
# applies_to fields that hold a list in records; a query gives one element of it
LIST_CONDITIONS = frozenset({"band_ghz", "bandwidth_mhz", "ppdu_format", "mcs", "nss", "non_ht_rate_mbps"})


@dataclass
class Evaluation:
    """Outcome of evaluating one query.

    Attributes:
        result: pass / fail / unknown, or a selection outcome (invalid_combination, missing_condition, no_record,
            ambiguous) or a record state (missing_source, not_applicable, manual_required, should_not_met).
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


def _invalid_condition(standard: Any, conditions: dict[str, Any]) -> tuple[str, str] | None:
    """Find the first query condition that is unknown or outside its allowed values.

    Numbers compare as values (5.0 is 5), as everywhere else in the evaluation. ru_tones must be an RU / MRU size of
    the query's standard (limits.RU_TONES), so open-ended or fractional sizes cannot slip past invalid combinations.

    Args:
        standard: The query's standard.
        conditions: The query's conditions.

    Returns:
        (field, reason) for the first bad condition, or None when all are valid.
    """
    for name, value in conditions.items():
        if name not in APPLIES_TO:
            return name, f"{name} is not a query condition; use the applies_to field names"
        if isinstance(value, float) and math.isfinite(value) and value.is_integer():
            value = int(value)
        if name == "ru_tones":
            valid = isinstance(value, int) and not isinstance(value, bool) and value in RU_TONES.get(standard, ())
        elif name in LIST_CONDITIONS:
            valid = APPLIES_TO[name]([value])
        else:
            valid = APPLIES_TO[name](value)
        if not valid:
            return name, f"{name} value {conditions[name]!r} is not allowed for {standard}"
    return None


def _check_legality(dataset: dict[str, Any], standard: Any, metric: Any,
                    conditions: dict[str, Any]) -> Evaluation | None:
    """Check the query's condition values, then compare it with the invalid combinations that list its metric.

    Entries whose ``metrics`` do not include the query metric are ignored entirely (they neither make the query
    invalid nor ask for conditions); a missing or unknown metric therefore checks no entry.

    Args:
        dataset: The dataset.
        standard: The query's standard.
        metric: The query's metric.
        conditions: The query's conditions.

    Returns:
        missing_condition naming the field when a condition is unknown or outside its values (see
        _invalid_condition); invalid_combination when any entry matches fully (whatever the order);
        missing_condition when entries could match but need conditions the query does not give; or None when the
        combination is legal.
    """
    bad = _invalid_condition(standard, conditions)
    if bad is not None:
        return Evaluation("missing_condition", missing=[bad[0]], details=[bad[1]])
    full_combos, missing_fields = [], set()
    for entry in dataset.get("invalid_combinations", []):
        if entry["standard"] != standard or metric not in entry["metrics"]:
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
    legality = _check_legality(dataset, query.get("standard"), query.get("metric"), conditions)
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
    return float(masks.mask_limit(requirement, offset, reference, {}))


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


def _judge_mask(requirement: dict[str, Any], usable: list[dict[str, Any]], context: dict[str, Any],
                details: list[str]) -> str:
    """Judge a mask requirement.

    Within one measurement every spectrum point counts: a point over the limit fails it; otherwise a point that is
    invalid or cannot be judged makes it unknown; an empty spectrum is unknown. Measurements then combine as for the
    other kinds (_combine_outcomes).
    """
    outcomes = []
    for measurement in usable:
        reference = _dec(measurement.get("reference_dbm_per_mhz"))
        spectrum = measurement.get("spectrum")
        if reference is None or not isinstance(spectrum, list):
            details.append(f"{requirement['id']}: ignored mask measurement without reference or spectrum")
            continue
        point_outcomes = []
        for point in spectrum:
            frequency = _dec(point[0]) if isinstance(point, list) and len(point) == 2 else None
            level = _dec(point[1]) if frequency is not None else None
            if frequency is None or level is None:
                details.append(f"{requirement['id']}: invalid spectrum point {point!r} -> unknown")
                point_outcomes.append(UNKNOWN)
                continue
            try:
                limit = masks.mask_limit(requirement, frequency, reference, context)
            except ValueError as error:
                details.append(f"{requirement['id']}: {frequency} MHz not judged ({error}) -> unknown")
                point_outcomes.append(UNKNOWN)
                continue
            details.append(f"{requirement['id']}: {frequency} MHz limit {float(limit):.3f} dBm/MHz, measured {level}")
            point_outcomes.append(PASS if level <= limit else FAIL)
        outcomes.append(_combine(point_outcomes, "all") if point_outcomes else UNKNOWN)
    return _combine_outcomes(outcomes)


def _judge_requirement(record: dict[str, Any], requirement: dict[str, Any], evidence: list[Any],
                       context: dict[str, Any], details: list[str]) -> str:
    """Judge one requirement from the usable measurements.

    Args:
        record: The selected record.
        requirement: One requirement of its limit.
        evidence: All measurements of the query.
        context: The validated mask geometry (see _mask_context).
        details: Collector of intermediate values and reasons.

    Returns:
        pass / fail / unknown.
    """
    usable = [measurement for measurement in evidence if _usable(record, requirement, measurement)]
    kind = requirement["kind"]
    if record["metric"] == "min_sensitivity":
        return _sensitivity(record, requirement, usable, details)
    if kind in ("max", "abs_max"):
        return _judge_values(requirement, usable, details)
    if kind == "mask":
        return _judge_mask(requirement, usable, context, details)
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


def _punctured_segments(raw: Any, bandwidth: Decimal) -> list[tuple[Decimal, Decimal]]:
    """Validate the query's punctured segments and merge touching ones (N x 20 MHz is one punctured channel).

    Args:
        raw: ``punctured_mhz`` from the query.
        bandwidth: The channel bandwidth in MHz.

    Returns:
        Sorted, merged (low, high) segments relative to the channel centre.

    Raises:
        ValueError: With what is wrong and the expected form.
    """
    if not isinstance(raw, list) or not raw:
        raise ValueError("punctured_mhz must be a non-empty list of [low_mhz, high_mhz] relative to the channel centre")
    half = bandwidth / 2
    segments = []
    for item in raw:
        low = _dec(item[0]) if isinstance(item, list) and len(item) == 2 else None
        high = _dec(item[1]) if low is not None else None
        if low is None or high is None or not -half <= low < high <= half or (low + half) % 20 or (high + half) % 20:
            raise ValueError(f"punctured segment {item!r} must be [low_mhz, high_mhz] on the 20 MHz grid of the "
                             f"{bandwidth} MHz channel")
        segments.append((low, high))
    merged: list[tuple[Decimal, Decimal]] = []
    for low, high in sorted(segments):
        if merged and low < merged[-1][1]:
            raise ValueError("punctured segments overlap")
        if merged and low == merged[-1][1]:
            merged[-1] = (merged[-1][0], high)
        else:
            merged.append((low, high))
    if merged == [(-half, half)]:
        raise ValueError("punctured_mhz leaves no occupied subchannel")
    return merged


def _segment_centers(raw: Any) -> tuple[Decimal, Decimal]:
    """Validate the query's 80+80 segment centres.

    Raises:
        ValueError: When they are not two finite numbers more than 80 MHz apart.
    """
    first = _dec(raw[0]) if isinstance(raw, list) and len(raw) == 2 else None
    second = _dec(raw[1]) if first is not None else None
    if first is None or second is None or abs(first - second) <= 80:
        raise ValueError("segment_centers_mhz must be [c1_mhz, c2_mhz], two 80 MHz segment centres more than 80 MHz "
                         "apart, in the frame of the spectrum frequencies")
    return first, second


def _mask_context(record: dict[str, Any], query: dict[str, Any]) -> tuple[dict[str, Any], Evaluation | None]:
    """Read and validate the mask geometry the record's algorithms need from the query.

    Args:
        record: The selected record.
        query: The query (``punctured_mhz``, ``segment_centers_mhz``, ``conditions.bandwidth_mhz``).

    Returns:
        (context for masks.mask_limit, None), or ({}, missing_condition naming the absent or invalid query field).
    """
    limit = record["limit"]
    requirements = [requirement for option in limit["options"] for requirement in option["all_of"]] \
        if limit.get("kind") == "any_of" else [limit]
    algorithms = {requirement.get("algorithm") for requirement in requirements}
    context: dict[str, Any] = {}
    field_name = ""
    try:
        if algorithms & {"he_puncture", "eht_puncture"}:
            field_name = "bandwidth_mhz"
            bandwidth = _dec(query.get("conditions", {}).get("bandwidth_mhz"))
            if bandwidth is None or bandwidth not in BANDWIDTHS_MHZ:
                raise ValueError(f"a punctured mask needs conditions.bandwidth_mhz, one of {list(BANDWIDTHS_MHZ)}")
            field_name = "punctured_mhz"
            context.update(bandwidth=bandwidth, punctured=_punctured_segments(query.get("punctured_mhz"), bandwidth))
        if "80p80" in algorithms:
            field_name = "segment_centers_mhz"
            context["centers"] = _segment_centers(query.get("segment_centers_mhz"))
    except ValueError as error:
        return {}, Evaluation("missing_condition", record_id=record["id"], missing=[field_name], details=[str(error)])
    return context, None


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
    context, missing_geometry = _mask_context(record, query)
    if missing_geometry is not None:
        return missing_geometry
    measurements = evidence if isinstance(evidence, list) else []
    limit = record["limit"]
    if limit.get("kind") == "any_of":
        option_results = []
        for option in limit["options"]:
            group = []
            for requirement in option["all_of"]:
                result = _judge_requirement(record, requirement, measurements, context, evaluation.details)
                evaluation.requirements[requirement["id"]] = result
                group.append(result)
            option_results.append(_combine(group, "all"))
        result = _combine(option_results, "any")
    else:
        result = _judge_requirement(record, limit, measurements, context, evaluation.details)
        evaluation.requirements[limit["id"]] = result
    if record["requirement_level"] == "should" and result == FAIL:
        result = "should_not_met"
    evaluation.result = result
    return evaluation
