"""Tests for the reference evaluation (evaluate.py): repository samples with hand-derived expectations, plus
synthetic cases for rules the representative data does not exercise."""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import pytest

from ieee80211_spec.evaluate import evaluate, plain_mask_limit
from ieee80211_spec.limits import load_sources, validate_dataset
from tests.test_limits import dataset, gap_record, verified_record

REPO = Path(__file__).resolve().parent.parent
SAMPLES = json.loads((REPO / "limits" / "samples" / "evaluation_samples.json").read_text(encoding="utf-8"))


@pytest.fixture(name="repo_dataset", scope="module")
def fixture_repo_dataset() -> dict[str, Any]:
    """Return the repository's limits sources as one validated draft dataset."""
    data = load_sources(REPO / "limits")
    data["release_status"] = "draft"
    assert not validate_dataset(data)
    return data


@pytest.mark.parametrize("sample", SAMPLES, ids=[sample["name"] for sample in SAMPLES])
def test_repository_samples(repo_dataset: dict[str, Any], sample: dict[str, Any]) -> None:
    """Each sample's fixed, hand-derived expectation matches the evaluation of the repository data."""
    result = evaluate(repo_dataset, sample["query"], sample["evidence"])
    expected = sample["expected"]
    assert result.result == expected["result"], result.details
    assert result.record_id == expected.get("record_id", "")
    if "requirements" in expected:
        assert result.requirements == expected["requirements"]
    if "missing" in expected:
        assert result.missing == expected["missing"]
    if "limits_dbm_per_mhz" in expected:
        record = next(rec for rec in repo_dataset["records"] if rec["id"] == expected["record_id"])
        for offset, limit in expected["limits_dbm_per_mhz"].items():
            assert plain_mask_limit(record["limit"], float(offset), 0.0) == pytest.approx(limit, abs=1e-3)


def test_plain_mask_anchor_points() -> None:
    """Hand-computed mask values: breakpoints, interpolation, absolute-limit start (> vs >=)."""
    mask: dict[str, Any] = {"algorithm": "plain",
                            "points": [{"offset_mhz": 19.5, "dbr": 0}, {"offset_mhz": 20.5, "dbr": -20},
                       {"offset_mhz": 40, "dbr": -28}, {"offset_mhz": 60, "dbr": -40}],
            "absolute_limit": {"value": -56, "unit": "dBm/MHz", "from_offset_mhz": 19.5, "from_inclusive": False}}
    assert plain_mask_limit(mask, 10, -10) == -10
    assert plain_mask_limit(mask, 19.5, -10) == -10
    assert plain_mask_limit(mask, 20, -10) == pytest.approx(-20)
    assert plain_mask_limit(mask, 30.25, -10) == pytest.approx(-34)
    assert plain_mask_limit(mask, 100, -10) == -50
    low = dict(mask, absolute_limit=dict(mask["absolute_limit"], value=-5))
    assert plain_mask_limit(low, 19.5, -10) == -10
    assert plain_mask_limit(low, 19.6, -10) == -5


def test_invalid_combinations_and_ambiguity() -> None:
    """A fully matching invalid combination wins; a partial one needs the missing field; two records are ambiguous."""
    combo = {"id": "11ax.combo.dcm_nss3", "standard": "11ax", "applies_to": {"dcm": True, "nss": [3, 4]},
             "source_refs": [verified_record()["source_refs"][0]]}
    data = dataset(verified_record(), verified_record("11ax.evm.su_mu.mcs9b"), invalid_combinations=[combo])
    query: dict[str, Any] = {"standard": "11ax", "metric": "evm",
                             "conditions": {"ppdu_format": "HE_SU", "mcs": 9, "dcm": True}}
    assert evaluate(data, query, []).result == "missing_condition"
    assert evaluate(data, query, []).missing == ["nss"]
    query["conditions"]["nss"] = 3
    assert evaluate(data, query, []).result == "invalid_combination"
    query["conditions"].update(dcm=False, nss=1)
    assert evaluate(data, query, []).result == "ambiguous"


def test_sensitivity_single_point_rule() -> None:
    """PER below the threshold at or under the limit passes; failing PER only fails at the limit itself."""
    record = verified_record("11ax.sens.bw20.mcs0", metric="min_sensitivity",
                             applies_to={"mcs": [0]}, limit={"id": "r1", "kind": "max", "value": -82, "unit": "dBm"},
                             test_conditions={"per_threshold": {"value": 10, "unit": "%", "operator": "lt"}})
    data = dataset(record)
    query = {"standard": "11ax", "metric": "min_sensitivity", "conditions": {"mcs": 0}}
    settings = {"per_threshold": {"value": 10, "unit": "%", "operator": "lt"}}
    cases = [(-83, 5, "pass"), (-82, 9.9, "pass"), (-82, 10, "fail"), (-85, 20, "unknown"), (-80, 1, "unknown")]
    for level, per, expected in cases:
        evidence = [{"settings": settings, "input_dbm": level, "per_percent": per}]
        assert evaluate(data, query, evidence).result == expected, (level, per)


def test_abs_max_max_of_should_and_mask_geometry() -> None:
    """abs_max uses the reference; max_of computes its threshold; should failures are not fails; 80+80 needs centres."""
    cfo = verified_record("c", metric="tb_residual_cfo", applies_to={"mcs": [1]},
                          limit={"id": "r1", "kind": "abs_max", "value": 350, "unit": "Hz", "reference": 0})
    power = verified_record("p", metric="tb_min_tx_power", applies_to={"mcs": [2]},
                            limit={"id": "r1", "kind": "max_of", "unit": "dBm",
                                   "terms": [{"input": "p_max_mcs0_dbm", "offset_db": -32}, {"value_dbm": -10}],
                                   "compare": {"measured": "min_achievable_tx_power_per_chain_dbm",
                                               "operator": "le"}})
    ratio = verified_record("r", metric="tb_field_power_ratio", applies_to={"mcs": [3]}, requirement_level="should",
                            limit={"id": "r1", "kind": "max", "value": 3, "unit": "dB"})
    eht = verified_record("e", metric="spectral_mask", applies_to={"mcs": [4]}, interpretation={
        "rule": "r", "reason": "w", "decided_by": "user", "date": "2030-01-01"},
        limit={"id": "r1", "kind": "mask", "algorithm": "80p80", "zero_rule": True, "points": [[39.5, 0], [40.5, -20]],
               "absolute_limit": {"value": -39, "unit": "dBm/MHz", "from_offset_mhz": 0, "from_inclusive": True}})
    data = dataset(cfo, power, ratio, eht, gap_record())

    def run(metric: str, mcs: int, evidence: list[dict[str, Any]]) -> str:
        """Evaluate one synthetic query."""
        return evaluate(data, {"standard": "11ax", "metric": metric, "conditions": {"mcs": mcs}}, evidence).result

    assert run("tb_residual_cfo", 1, [{"value": -340}]) == "pass"
    assert run("tb_residual_cfo", 1, [{"value": 351}]) == "fail"
    assert run("tb_min_tx_power", 2, [{"p_max_mcs0_dbm": 20, "min_achievable_tx_power_per_chain_dbm": -12}]) == "pass"
    assert run("tb_min_tx_power", 2, [{"p_max_mcs0_dbm": 25, "min_achievable_tx_power_per_chain_dbm": -6}]) == "fail"
    assert run("tb_min_tx_power", 2, [{"min_achievable_tx_power_per_chain_dbm": -12}]) == "unknown"
    assert run("tb_field_power_ratio", 3, [{"value": 4}]) == "should_not_met"
    assert run("spectral_mask", 4, []) == "missing_condition"


ROOM = {"temperature": "room"}
INTERP = {"rule": "r", "reason": "w", "decided_by": "user", "date": "2030-01-01"}


def run_one(record: dict[str, Any], conditions: dict[str, Any], evidence: list[Any], **extra: Any) -> str:
    """Evaluate one synthetic record with the given query conditions and evidence."""
    data = dataset(record, **extra)
    query = {"standard": record["standard"], "metric": record["metric"], "conditions": conditions}
    return evaluate(data, query, evidence).result


def test_invalid_combination_order_does_not_matter() -> None:
    """A full match wins over a partial one in either order."""
    ref = verified_record()["source_refs"][0]
    partial = {"id": "a.needs_nss", "standard": "11be", "applies_to": {"mcs": [14], "nss": [2, 3]},
               "source_refs": [ref]}
    full = {"id": "b.tb", "standard": "11be", "applies_to": {"mcs": [14], "ppdu_format": ["EHT_TB"]},
            "source_refs": [ref]}
    record = verified_record("x", standard="11be", applies_to={"mcs": [14]})
    for order in ([partial, full], [full, partial]):
        assert run_one(record, {"mcs": 14, "ppdu_format": "EHT_TB"}, [], invalid_combinations=order) == \
            "invalid_combination"


def test_stricter_candidate_is_not_skipped() -> None:
    """When one record matches fully and another needs a missing field, the answer is missing_condition."""
    loose = verified_record("a", applies_to={"mcs": [9]})
    strict = verified_record("b", applies_to={"mcs": [9], "nss": [1]})
    data = dataset(loose, strict)
    result = evaluate(data, {"standard": "11ax", "metric": "evm", "conditions": {"mcs": 9}}, [])
    assert (result.result, result.missing) == ("missing_condition", ["nss"])


def test_tx_power_window_is_checked_numerically() -> None:
    """The window needs the actual power and both bounds; lower bound in, upper bound out."""
    window = {"min": "tb_min_tx_power_threshold", "max": "p_max_mcs7_dbm", "min_inclusive": True,
              "max_inclusive": False}
    record = verified_record("w", metric="tb_low_power_evm", applies_to={"mcs": [3]},
                             limit={"id": "r1", "kind": "max", "value": -27, "unit": "dB"},
                             test_conditions={"tx_power_window": window})
    bounds = {"tb_min_tx_power_threshold": -10, "p_max_mcs7_dbm": 15}
    cases = [
        ({"settings": {"tx_power_window": window}, "value": -30}, "unknown"),
        ({"tx_power_dbm": -10, **bounds, "value": -30}, "pass"),
        ({"tx_power_dbm": -10, **bounds, "value": -26}, "fail"),
        ({"tx_power_dbm": 15, **bounds, "value": -30}, "unknown"),
        ({"tx_power_dbm": 20, **bounds, "value": -30}, "unknown"),
        ({"tx_power_dbm": 0, "p_max_mcs7_dbm": 15, "value": -30}, "unknown"),
    ]
    for measurement, expected in cases:
        assert run_one(record, {"mcs": 3}, [measurement]) == expected, measurement


def test_rx_level_range_uses_the_received_power() -> None:
    """RSSI accuracy evidence must state the actual received power inside the range."""
    record = verified_record("r", metric="tb_rssi_accuracy", applies_to={"device_class": "A"},
                             limit={"id": "r1", "kind": "abs_max", "value": 3, "unit": "dB", "reference": 0},
                             test_conditions={**ROOM, "rx_level_range_dbm": {"min": -82, "max": -20}})
    settings = {"settings": ROOM}
    assert run_one(record, {"device_class": "A"}, [{**settings, "received_power_dbm": -50, "value": 2.5}]) == "pass"
    assert run_one(record, {"device_class": "A"}, [{**settings, "received_power_dbm": -85, "value": 2.5}]) == "unknown"
    copied = {"settings": {**ROOM, "rx_level_range_dbm": {"min": -82, "max": -20}}, "value": 2.5}
    assert run_one(record, {"device_class": "A"}, [copied]) == "unknown"


@pytest.mark.parametrize("value", [math.nan, -math.inf, None, "-33", True, False])
def test_invalid_evidence_values_give_unknown(value: Any) -> None:
    """Non-finite, missing, text or boolean values are ignored (unknown), never judged or raised."""
    record = verified_record("v", applies_to={"mcs": [9]})
    assert run_one(record, {"mcs": 9}, [{"value": value}]) == "unknown"
    cfo = verified_record("c", metric="tb_residual_cfo", applies_to={"mcs": [1]},
                          limit={"id": "r1", "kind": "abs_max", "value": 350, "unit": "Hz", "reference": 0})
    assert run_one(cfo, {"mcs": 1}, [{"value": value}]) == "unknown"


def test_invalid_settings_and_measurements_are_not_used() -> None:
    """stbc 0 is not stbc false; non-object measurements and impossible PER values are ignored."""
    record = verified_record("s", applies_to={"mcs": [9]}, test_conditions={"stbc": False})
    assert run_one(record, {"mcs": 9}, [{"settings": {"stbc": 0}, "value": -40}]) == "unknown"
    assert run_one(record, {"mcs": 9}, ["text", None, 5]) == "unknown"
    sensitivity = verified_record("p", metric="min_sensitivity", applies_to={"mcs": [0]},
                                  limit={"id": "r1", "kind": "max", "value": -82, "unit": "dBm"},
                                  test_conditions={"per_threshold": {"value": 10, "unit": "%", "operator": "lt"}})
    per = {"settings": {"per_threshold": {"value": 10, "unit": "%", "operator": "lt"}}}
    assert run_one(sensitivity, {"mcs": 0}, [{**per, "input_dbm": -83, "per_percent": 150}]) == "unknown"
    assert run_one(sensitivity, {"mcs": 0}, [{**per, "input_dbm": -83, "per_percent": -1}]) == "unknown"


def test_abs_max_with_decimal_reference_end_points() -> None:
    """TB start time 16 +/- 0.4 us: both decimal end points pass, the next values outside fail."""
    record = verified_record("t", metric="tb_start_time", applies_to={"mcs": [5]},
                             limit={"id": "r1", "kind": "abs_max", "value": 0.4, "unit": "us", "reference": 16})
    for value, expected in ((15.6, "pass"), (16.4, "pass"), (15.59, "fail"), (16.41, "fail"), (16, "pass")):
        assert run_one(record, {"mcs": 5}, [{"value": value}]) == expected, value


def test_mixed_evidence_and_max_of_end_points() -> None:
    """One failing measurement fails the requirement; max_of passes exactly at either branch's threshold."""
    record = verified_record("m", applies_to={"mcs": [9]})
    assert run_one(record, {"mcs": 9}, [{"value": -33}, {"value": -31}]) == "fail"
    power = verified_record("p", metric="tb_min_tx_power", applies_to={"mcs": [2]},
                            limit={"id": "r1", "kind": "max_of", "unit": "dBm",
                                   "terms": [{"input": "p_max_mcs0_dbm", "offset_db": -32}, {"value_dbm": -10}],
                                   "compare": {"measured": "min_achievable_tx_power_per_chain_dbm", "operator": "le"}})
    assert run_one(power, {"mcs": 2}, [{"p_max_mcs0_dbm": 25, "min_achievable_tx_power_per_chain_dbm": -7}]) == "pass"
    assert run_one(power, {"mcs": 2}, [{"p_max_mcs0_dbm": 20, "min_achievable_tx_power_per_chain_dbm": -10}]) == "pass"
    assert run_one(power, {"mcs": 2}, [{"p_max_mcs0_dbm": 20, "min_achievable_tx_power_per_chain_dbm": -9.9}]) == "fail"
    assert run_one(power, {"mcs": 2}, [{"p_max_mcs0_dbm": 20, "tx_power_dbm": -20}]) == "unknown"
