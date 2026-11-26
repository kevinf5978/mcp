"""Tests for the limits dataset validation and export (limits.py) with synthetic records (no IEEE values needed)."""
from __future__ import annotations

import copy
import json
import math
import os
from pathlib import Path
from typing import Any

import pytest

from ieee80211_spec import limits
from ieee80211_spec.limits import (
    check_sources,
    check_verifications,
    coverage_gaps,
    export_dataset,
    record_sha256,
    validate_coverage,
    validate_dataset,
)
from ieee80211_spec.store import SpecError

DOC = "IEEE Std 802.11zz-2030"
DOC2 = "IEEE Std 802.11zy-2030"
SHA = "ab" * 32
SHA2 = "cd" * 32
REF = {"role": "limit", "doc_id": DOC, "clause": "9.2", "table": "9-7", "locator": "row A",
       "pdf_pages": [12], "printed_pages": ["11"]}
ABSOLUTE = {"value": -39, "unit": "dBm/MHz", "from_offset_mhz": 0, "from_inclusive": True}
INTERPRETATION = {"rule": "r", "reason": "why", "decided_by": "user", "date": "2030-01-01"}


def verified_record(record_id: str = "11ax.evm.su_mu.mcs9", **changes: Any) -> dict[str, Any]:
    """Return a valid verified record, with optional field changes (None removes the field)."""
    record: dict[str, Any] = {
        "id": record_id, "standard": "11ax", "metric": "evm",
        "applies_to": {"ppdu_format": ["HE_SU"], "mcs": [9], "dcm": False},
        "limit": {"id": "r1", "kind": "max", "value": -32, "unit": "dB"},
        "status": "verified", "evaluation": "automatic", "requirement_level": "shall",
        "source_refs": [dict(REF)], "verification_id": f"v-{record_id}", "summary": "Synthetic EVM limit.",
    }
    for key, value in changes.items():
        if value is None:
            record.pop(key, None)
        else:
            record[key] = value
    return record


def gap_record(record_id: str = "11ax.evm.su_mu.mcs8", **changes: Any) -> dict[str, Any]:
    """Return a valid missing_source record."""
    base = {"status": "missing_source", "reason": "source_row_missing", "limit": None, "evaluation": None,
            "requirement_level": None}
    base.update(changes)
    return verified_record(record_id, **base)


def dataset(*records: Any, **changes: Any) -> dict[str, Any]:
    """Return a dataset holding the records, with optional file-level changes."""
    data: dict[str, Any] = {
        "schema_version": "0.2", "dataset_version": "2030-01-01.1", "release_status": "draft",
        "sources": [{"doc_id": DOC, "file_sha256": SHA, "pages": 20, "corrigenda": []},
                    {"doc_id": DOC2, "file_sha256": SHA2, "pages": 10, "corrigenda": []}],
        "invalid_combinations": [], "records": list(records),
    }
    data.update(changes)
    return data


def problems_for(*records: Any, **changes: Any) -> list[str]:
    """Return validation problems of a dataset built from the records."""
    return validate_dataset(dataset(*records, **changes))


def has(problems: list[str], text: str) -> bool:
    """Return True when one of the problems contains ``text``."""
    return any(text in problem for problem in problems)


def test_valid_records_have_no_problems() -> None:
    """Valid verified, missing_source and not_applicable records pass; integer printed pages are accepted."""
    not_applicable = verified_record("11be.evm.tb_above.mcs14", status="not_applicable", limit=None, evaluation=None,
                                     requirement_level=None, source_refs=[dict(REF, role="not_applicable_basis")])
    unverified = gap_record("11ax.evm.su_mu.mcs7", reason="not_yet_verified", verification_id=None)
    integer_pages = verified_record("11ax.evm.su_mu.mcs5", source_refs=[dict(REF, printed_pages=[11])])
    assert not problems_for(verified_record(), gap_record(), not_applicable, unverified, integer_pages)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"id": None}, "id must be lowercase text"),
        ({"id": "Bad ID"}, "id must be lowercase text"),
        ({"standard": "11n"}, "standard"),
        ({"standard": []}, "standard"),
        ({"metric": "power"}, "metric"),
        ({"extra": 1}, "extra is not a schema 0.2 record field"),
        ({"applies_to": {"mcs": [9], "bandwidth": [20]}}, "applies_to.bandwidth is not a schema 0.2 field"),
        ({"applies_to": {"mcs": [16]}}, "applies_to.mcs has an invalid value"),
        ({"evaluation": None}, "verified record needs evaluation"),
        ({"requirement_level": "may"}, "requirement_level"),
        ({"reason": "not_yet_verified"}, "must not have reason"),
        ({"verification_id": ""}, "verification_id must be non-empty text"),
        ({"verification_id": 5}, "verification_id must be non-empty text"),
        ({"limit": {"id": "r1", "kind": "max", "value": -32, "unit": "dBr"}}, "evm limits must be in dB"),
        ({"limit": {"id": "r1", "kind": "max", "value": math.nan, "unit": "dB"}}, "finite numeric value"),
        ({"limit": {"id": "r1", "kind": "max", "value": -32, "unit": "dB", "operator": "ge"}}, "max needs exactly"),
        ({"limit": {"id": "r1", "kind": "between"}}, "unknown requirement kind"),
        ({"source_refs": [dict(REF, doc_id="other")]}, "is not listed in sources"),
        ({"source_refs": [dict(REF, figure="9-1")]}, "only one of table / figure / equation"),
        ({"source_refs": [dict(REF, printed_pages=[])]}, "same length"),
        ({"source_refs": [dict(REF, note="x")]}, "source_ref needs role"),
        ({"interpretation": {"rule": "x"}}, "interpretation"),
        ({"summary": ""}, "summary is required"),
    ],
)
def test_record_rules(changes: dict[str, Any], message: str) -> None:
    """Each broken rule is reported with a reason, never with an exception."""
    problems = problems_for(verified_record(**changes))
    assert has(problems, message), problems


def test_status_rules() -> None:
    """not_applicable needs its basis and no limit; missing_source needs a reason, no limit and a verification."""
    bad_na = verified_record("na2", status="not_applicable", evaluation=None, requirement_level=None)
    bad_missing = gap_record("ms2", reason="guess", limit={"id": "r1", "kind": "max", "value": -1, "unit": "dB"})
    no_verification = gap_record("ms3", verification_id=None)
    problems = problems_for(bad_na, bad_missing, no_verification)
    for message in ("na2: not_applicable record must not have limit",
                    "na2: not_applicable needs a not_applicable_basis",
                    "ms2: missing_source record must not have limit", "ms2: missing_source needs reason",
                    "ms3: missing_source needs a verification_id"):
        assert has(problems, message), (message, problems)


def test_any_of_structure() -> None:
    """any_of is exactly two levels, not empty, not nested, with unique requirement ids."""
    branch: dict[str, Any] = {"kind": "any_of", "options": [
        {"all_of": [{"id": "r1", "kind": "max", "value": -35, "unit": "dB",
                     "when": {"amplitude_drift_compensation": False}}]},
        {"all_of": [{"id": "r2", "kind": "max", "value": -35, "unit": "dB",
                     "when": {"amplitude_drift_compensation": True}},
                    {"id": "r3", "kind": "max", "value": -32, "unit": "dB",
                     "when": {"amplitude_drift_compensation": False}}]},
    ]}
    assert not problems_for(verified_record(limit=branch))
    broken = copy.deepcopy(branch)
    broken["options"][1]["all_of"][1]["id"] = "r1"
    broken["options"].append({"all_of": []})
    broken["options"][0]["all_of"][0]["when"] = {"temperature": "room"}
    broken["options"][1]["all_of"].append({"kind": "any_of", "options": []})
    problems = problems_for(verified_record(limit=broken))
    for message in ("missing or repeated", "not empty", "when must be", "cannot be nested"):
        assert has(problems, message), (message, problems)
    assert has(problems_for(verified_record(limit=dict(branch, extra=1))), "any_of needs exactly")


def eht_mask() -> dict[str, Any]:
    """Return a valid eht_puncture mask requirement."""
    return {"id": "r1", "kind": "mask", "algorithm": "eht_puncture", "absolute_limit": dict(ABSOLUTE),
            "base_points": [[9.75, 0], [10.5, -20]],
            "cases": {"edge": {"points": [[0, 0], [0.5, -20], ["M/2", -28]], "M": "occupied_span"},
                      "non_edge_ge40": {"points": [[0, 0], [0.5, -20], ["M/2", -25]],
                                        "M": "adjacent_contiguous_occupied"},
                      "non_edge_20": {"points": [[0, 0], [0.5, -20], [10, -23], [19.5, -20], [20, 0]]}}}


def mask_record(limit: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """Return a spectral mask record with the given limit."""
    return verified_record("11ax.mask.5g.bw20", metric="spectral_mask",
                           applies_to={"band_ghz": [5], "bandwidth_mhz": [20]}, limit=limit, **changes)


def test_mask_algorithms() -> None:
    """Points increase, fields are closed per algorithm, EHT puncturing has exactly its three cases."""
    plain = {"id": "r1", "kind": "mask", "algorithm": "plain", "absolute_limit": dict(ABSOLUTE),
             "points": [{"offset_mhz": 9.75, "dbr": 0}, {"offset_mhz": 10.5, "dbr": -20}]}
    assert not problems_for(mask_record(plain))
    assert not problems_for(mask_record(eht_mask(), interpretation=dict(INTERPRETATION)))
    extra_case = eht_mask()
    extra_case["cases"]["edge"]["extra"] = 1
    m_in_20 = eht_mask()
    m_in_20["cases"]["non_edge_20"]["points"][2] = ["M/2", -23]
    cases: list[tuple[dict[str, Any], str]] = [
        (dict(plain, points=[{"offset_mhz": 10.5, "dbr": -20}, {"offset_mhz": 9.75, "dbr": 0}]),
         "must be non-negative"),
        (dict(plain, absolute_limit={"value": -39, "unit": "dBm/MHz", "from_offset_mhz": 0}), "from_inclusive"),
        (dict(plain, zero_rule=True), "plain mask needs exactly"),
        (dict(plain, algorithm="fancy"), "unknown mask"),
        (extra_case, "case edge needs exactly"),
        (m_in_20, "invalid mask point"),
    ]
    for limit, message in cases:
        problems = problems_for(mask_record(limit, interpretation=dict(INTERPRETATION)))
        assert has(problems, message), (message, problems)


def test_special_kinds() -> None:
    """max_of uses enumerated inputs and the fixed compare; equation_ref parameters are typed and manual."""
    max_of: dict[str, Any] = {"id": "r1", "kind": "max_of", "unit": "dBm",
                              "terms": [{"input": "p_max_mcs0_dbm", "offset_db": -32}, {"value_dbm": -10}],
                              "compare": {"measured": "min_achievable_tx_power_per_chain_dbm", "operator": "le"}}
    equation = {"id": "r1", "kind": "equation_ref", "equations": ["27-143"],
                "parameters": {"floor_db": -35, "r_by_ru_tones": {"26": 1}}}
    tb = {"applies_to": {"ppdu_format": ["HE_TB"]}}
    assert not problems_for(verified_record("a", metric="tb_min_tx_power", limit=max_of, **tb))
    assert not problems_for(verified_record("b", metric="tb_unoccupied_evm", limit=equation,
                                            evaluation="manual_required", **tb))
    bad_input = copy.deepcopy(max_of)
    bad_input["terms"][0]["input"] = "actual_tx_power"
    bad_params = dict(equation, parameters={"floor_db": {}, "r_by_ru_tones": "x"})
    problems = problems_for(verified_record("a", metric="tb_min_tx_power", limit=bad_input, **tb),
                            verified_record("b", metric="tb_unoccupied_evm", limit=equation, **tb),
                            verified_record("c", metric="tb_unoccupied_evm", limit=bad_params,
                                            evaluation="manual_required", **tb))
    for message in ("a: max_of needs", "b: equation_ref records must be manual_required", "c: equation_ref parameters"):
        assert has(problems, message), (message, problems)


@pytest.mark.parametrize(
    ("record", "message"),
    [
        (lambda: mask_record(eht_mask()), "eht_puncture masks apply the user's engineering reading"),
        (lambda: mask_record({"id": "r1", "kind": "mask", "algorithm": "he_puncture", "absolute_limit": dict(ABSOLUTE),
                              "points": [[9.75, 0], [10.5, -20]]}),
         "he_puncture masks apply the user's engineering reading"),
        (lambda: verified_record("t", metric="tb_abs_power_accuracy", applies_to={"device_class": "A"},
                                 limit={"id": "r1", "kind": "abs_max", "value": 3, "unit": "dB", "reference": 0},
                                 test_conditions={"temperature": "room"}, interpretation=dict(INTERPRETATION)),
         "tb_abs_power_accuracy must be manual_required"),
        (lambda: verified_record("t", metric="tb_rel_power_accuracy", applies_to={"device_class": "B"},
                                 limit={"id": "r1", "kind": "abs_max", "value": 3, "unit": "dB", "reference": 0},
                                 interpretation=dict(INTERPRETATION)),
         "room temperature only"),
        (lambda: verified_record("t", metric="tb_low_power_evm",
                                 test_conditions={"tx_power_window": {"min": "p_max_mcs0_dbm", "max": "p_max_mcs7_dbm",
                                                                      "min_inclusive": False, "max_inclusive": True}}),
         "test_conditions.tx_power_window has an invalid value"),
        (lambda: verified_record("t", metric="tb_low_power_evm"), "needs test_conditions.tx_power_window"),
        (lambda: verified_record("t", metric="min_sensitivity", limit={"id": "r1", "kind": "max", "value": -82,
                                                                      "unit": "dBm"},
                                 test_conditions={"per_threshold": {"value": 99, "unit": "%", "operator": "lt"}}),
         "test_conditions.per_threshold has an invalid value"),
        (lambda: verified_record("t", test_conditions={"per_threshold": {"value": 10, "unit": "%", "operator": "lt"}}),
         "per_threshold belongs to min_sensitivity"),
        (lambda: verified_record("t", metric="center_freq_tolerance"), "must use ['abs_max']"),
        (lambda: verified_record("t", metric="center_freq_tolerance",
                                 limit={"id": "r1", "kind": "abs_max", "value": 20, "unit": "ppm", "reference": 5}),
         "must use reference 0"),
        (lambda: verified_record("t", standard="11ac", metric="spectral_mask", applies_to={"segments": "80+80"},
                                 limit={"id": "r1", "kind": "mask", "algorithm": "80p80", "zero_rule": True,
                                        "points": [[39, 0], [41, -20]], "absolute_limit": dict(ABSOLUTE)},
                                 interpretation=dict(INTERPRETATION)),
         "VHT 80+80 mask is only allowed for segment_peaks equal"),
    ],
)
def test_contract_rules(record: Any, message: str) -> None:
    """Fixed contract rules and the user's decisions are enforced."""
    assert has(problems_for(record()), message), problems_for(record())


def test_file_level_and_invalid_combinations() -> None:
    """File-level fields, sources and invalid_combinations are checked; ids are unique across both."""
    combo = {"id": "11ax.combo.dcm_nss3", "standard": "11ax", "metrics": ["evm", "min_sensitivity"],
             "applies_to": {"dcm": True, "nss": [3, 4]}, "source_refs": [dict(REF)]}
    assert not problems_for(verified_record(), invalid_combinations=[combo])
    problems = problems_for(
        verified_record("11ax.combo.dcm_nss3"), verified_record("11ax.combo.dcm_nss3"), None,
        invalid_combinations=[combo, {"id": "x"}], schema_version="0.1", release_status="final", extra=True,
        sources=[{"doc_id": DOC, "file_sha256": "short", "pages": 1, "corrigenda": []},
                 {"doc_id": DOC2, "file_sha256": SHA2, "pages": 1, "corrigenda": []},
                 {"doc_id": DOC2, "file_sha256": SHA2, "pages": 1, "corrigenda": []}])
    for message in ("schema_version", "release_status", "invalid source entry", "duplicate doc_id", "extra is not",
                    "duplicate id", "entries need exactly", "a record must be an object"):
        assert has(problems, message), (message, problems)


@pytest.mark.parametrize("metrics", [None, [], ["evm", "evm"], ["mask"], "evm", [1]])
def test_invalid_combination_metrics_are_checked(metrics: Any) -> None:
    """metrics is required: a non-empty list of distinct schema metric names (no wildcard, no default)."""
    combo: dict[str, Any] = {"id": "11ax.combo.x", "standard": "11ax", "applies_to": {"dcm": True, "nss": [3]},
                             "source_refs": [dict(REF)]}
    if metrics is not None:
        combo["metrics"] = metrics
    problems = problems_for(verified_record(), invalid_combinations=[combo])
    expected = "entries need exactly" if metrics is None else "metrics must be a non-empty list"
    assert has(problems, expected), problems


@pytest.mark.parametrize(("rates", "valid"), [([6, 54], True), ([5], False), ([6.0], False), ([], False)])
def test_non_ht_rate_values(rates: Any, valid: bool) -> None:
    """non_ht_rate_mbps only takes the 20 MHz OFDM data rates as integers."""
    problems = problems_for(verified_record(applies_to={"ppdu_format": ["NON_HT_DUP"], "non_ht_rate_mbps": rates}))
    assert (not problems) is valid, problems


def write_verification(folder: Path, record: dict[str, Any], **changes: Any) -> None:
    """Write a confirming verification record for ``record`` into ``folder``."""
    hashes = {DOC: SHA, DOC2: SHA2}
    cited = sorted({ref["doc_id"] for ref in record["source_refs"]})
    entry: dict[str, Any] = {
        "verification_id": record["verification_id"], "record_id": record["id"],
        "record_sha256": record_sha256(record), "dataset_version": "2030-01-01.1",
        "sources": [{"doc_id": doc, "file_sha256": hashes[doc]} for doc in cited],
        "locator": "row A", "evidence": [{"kind": "page_image", "path": "pages/p12.png"}],
        "checked": ["value", "sign", "unit"], "result": "confirmed", "corrections": "",
        "interpretation_ref": None, "checked_by": "test", "checked_at": "2030-01-01", "method": "synthetic",
        "spot_checked_by": None, "spot_check_result": None, "draft_from": {"index_version": "x", "tool_commit": "y"},
    }
    entry.update(changes)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{record['verification_id']}.json").write_text(json.dumps(entry), encoding="utf-8")


def test_verification_binding(tmp_path: Path) -> None:
    """A verification must exist, confirm, be typed, and match the record content and every cited source file."""
    record = verified_record(source_refs=[dict(REF), dict(REF, doc_id=DOC2, role="condition")])
    data = dataset(record)
    assert has(check_verifications(data, tmp_path), "not found")
    write_verification(tmp_path, record)
    assert not check_verifications(data, tmp_path)
    changed = dataset(dict(record, summary="edited"))
    assert has(check_verifications(changed, tmp_path), "record changed after verification")
    bad_cases: list[tuple[dict[str, Any], str]] = [
        ({"result": "difference"}, "not 'confirmed'"),
        ({"sources": []}, "invalid values: ['sources']"),
        ({"sources": [{"doc_id": DOC, "file_sha256": SHA}]}, "exactly the cited documents"),
        ({"sources": [{"doc_id": DOC, "file_sha256": SHA}, {"doc_id": DOC2, "file_sha256": SHA}]},
         "exactly the cited documents"),
        ({"verification_id": "v-other"}, "verification belongs to"),
        ({"checked": "all"}, "invalid values: ['checked']"),
    ]
    for changes, message in bad_cases:
        write_verification(tmp_path, record, **changes)
        assert has(check_verifications(data, tmp_path), message), (message, check_verifications(data, tmp_path))
    (tmp_path / f"{record['verification_id']}.json").write_text("null", encoding="utf-8")
    assert has(check_verifications(data, tmp_path), "needs exactly")
    assert record_sha256(record) == record_sha256(dict(record, verification_id="other"))


def test_unreadable_verification_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A verification file that cannot be read is a reported problem, not a traceback."""
    record = verified_record()
    write_verification(tmp_path, record)
    real_read = Path.read_text

    def refuse(path: Path, *args: Any, **kwargs: Any) -> str:
        """Refuse to read verification files."""
        if path.parent == tmp_path:
            raise PermissionError(13, "Permission denied")
        return real_read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", refuse)
    assert has(check_verifications(dataset(record), tmp_path), "cannot read verification record")


def test_coverage_validation_and_gaps() -> None:
    """The coverage list is closed and typed; items need matching records with a releasable status."""
    record = verified_record()
    item = {"id": record["id"], "standard": "11ax", "metric": "evm", "applies_to": record["applies_to"]}
    good = {"items": [item], "excluded": [{"item": "x.y", "reason": "non-numeric"}]}
    assert not validate_coverage(good, release=True)
    for coverage, message in (({}, "needs exactly items and excluded"),
                              ({"itmes": [item], "excluded": []}, "needs exactly items and excluded"),
                              ({"items": [], "excluded": []}, "non-empty for a release"),
                              ({"items": [item, item], "excluded": []}, "unique"),
                              ({"items": [dict(item, metric="power")], "excluded": []}, "unknown standard or metric"),
                              ({"items": [item], "excluded": [{"item": "x"}]}, "excluded must be")):
        assert has(validate_coverage(coverage, release=True), message), (message, coverage)
    assert not validate_coverage({"items": [], "excluded": []}, release=False)
    data = dataset(record, gap_record("ms"))
    assert not coverage_gaps(data, good)
    other = dict(item, applies_to={"ppdu_format": ["HE_MU"], "mcs": [9], "dcm": False})
    missing = {"id": "absent", "standard": "11ax", "metric": "evm", "applies_to": {}}
    blocked = {"id": "ms", "standard": "11ax", "metric": "evm", "applies_to": record["applies_to"]}
    gaps = coverage_gaps(data, {"items": [other, missing, blocked], "excluded": []})
    for message in ("applies_to differs", "absent: no record", "ms: status missing_source"):
        assert has(gaps, message), (message, gaps)


def make_sources(root: Path, *records: dict[str, Any]) -> tuple[Path, Path, Path]:
    """Write a limits folder, coverage list and verifications for the records; return their paths."""
    limits_dir, verification_dir = root / "limits", root / "verification"
    (limits_dir / "records").mkdir(parents=True)
    header = {key: value for key, value in dataset().items() if key not in ("records", "release_status")}
    (limits_dir / "dataset.json").write_text(json.dumps(header), encoding="utf-8")
    (limits_dir / "records" / "evm.json").write_text(json.dumps(list(records)), encoding="utf-8")
    coverage = {"items": [{"id": rec["id"], "standard": rec["standard"], "metric": rec["metric"],
                           "applies_to": rec["applies_to"]} for rec in records], "excluded": []}
    coverage_path = root / "coverage.json"
    coverage_path.write_text(json.dumps(coverage), encoding="utf-8")
    for record in records:
        if "verification_id" in record:
            write_verification(verification_dir, record)
    return limits_dir, coverage_path, verification_dir


def test_export_draft_release_and_refusals(tmp_path: Path) -> None:
    """Draft export reports gaps; release refuses gaps; a complete release succeeds."""
    limits_dir, coverage_path, verification_dir = make_sources(tmp_path / "a", verified_record(), gap_record())
    output = tmp_path / "out" / "limits.json"
    count, gaps = export_dataset(limits_dir, coverage_path, verification_dir, output, release=False)
    assert count == 2 and len(gaps) == 1
    written = json.loads(output.read_text(encoding="utf-8"))
    assert written["release_status"] == "draft" and len(written["records"]) == 2
    before = output.read_bytes()
    with pytest.raises(SpecError, match="Release refused: 1 coverage items"):
        export_dataset(limits_dir, coverage_path, verification_dir, output, release=True)
    assert output.read_bytes() == before
    limits_dir, coverage_path, verification_dir = make_sources(tmp_path / "b", verified_record())
    released = tmp_path / "released.json"
    assert export_dataset(limits_dir, coverage_path, verification_dir, released, release=True) == (1, [])
    assert json.loads(released.read_text(encoding="utf-8"))["release_status"] == "released"


def test_release_refuses_empty_or_broken_coverage(tmp_path: Path) -> None:
    """An empty or malformed coverage list cannot lift the release gate; the earlier output stays."""
    limits_dir, coverage_path, verification_dir = make_sources(tmp_path, verified_record())
    output = tmp_path / "limits.json"
    output.write_text("previous", encoding="utf-8")
    broken_lists: list[dict[str, Any]] = [{}, {"items": [], "excluded": []}]
    for broken in broken_lists:
        coverage_path.write_text(json.dumps(broken), encoding="utf-8")
        with pytest.raises(SpecError, match="coverage list .* is invalid"):
            export_dataset(limits_dir, coverage_path, verification_dir, output, release=True)
    assert output.read_text(encoding="utf-8") == "previous"


def test_export_failures_keep_existing_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Invalid sources, a failed temp write, a failed replace and a failed cleanup leave the old output as it was."""
    limits_dir, coverage_path, verification_dir = make_sources(tmp_path, verified_record())
    output = tmp_path / "limits.json"
    output.write_text("previous", encoding="utf-8")
    (limits_dir / "records" / "bad.json").write_text(json.dumps([None, {"id": "bad", "standard": []}]),
                                                      encoding="utf-8")
    with pytest.raises(SpecError, match="nothing was written"):
        export_dataset(limits_dir, coverage_path, verification_dir, output, release=False)
    (limits_dir / "records" / "bad.json").unlink()

    def fail(*_args: object, **_kwargs: object) -> None:
        """Simulate a file-system failure."""
        raise OSError(28, "No space left on device")

    for target, name in ((Path, "write_text"), (os, "replace")):
        with monkeypatch.context() as patch:
            patch.setattr(target, name, fail)
            with pytest.raises(SpecError, match="existing file was not changed"):
                export_dataset(limits_dir, coverage_path, verification_dir, output, release=False)
        assert output.read_text(encoding="utf-8") == "previous"
    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", fail)
        export_dataset(limits_dir, coverage_path, verification_dir, output, release=False)
    assert json.loads(output.read_text(encoding="utf-8"))["release_status"] == "draft"


def test_checks_stop_before_dependent_stages(tmp_path: Path) -> None:
    """Structural problems are reported without running the verification stage (no traceback)."""
    limits_dir, coverage_path, verification_dir = make_sources(tmp_path, verified_record())
    (limits_dir / "records" / "evm.json").write_text(json.dumps([None]), encoding="utf-8")
    with pytest.raises(SpecError, match="a record must be an object"):
        check_sources(limits_dir, coverage_path, verification_dir, release=False)


def test_load_sources_errors(tmp_path: Path) -> None:
    """Missing files, invalid JSON and wrong top-level types give a fix-oriented error."""
    with pytest.raises(SpecError, match="Missing limits source file"):
        limits.load_sources(tmp_path)
    (tmp_path / "records").mkdir()
    (tmp_path / "dataset.json").write_text("{", encoding="utf-8")
    with pytest.raises(SpecError, match="Invalid JSON"):
        limits.load_sources(tmp_path)
    (tmp_path / "dataset.json").write_text("[]", encoding="utf-8")
    with pytest.raises(SpecError, match="must be a JSON object"):
        limits.load_sources(tmp_path)
    (tmp_path / "dataset.json").write_text("{}", encoding="utf-8")
    (tmp_path / "records" / "a.json").write_text("{}", encoding="utf-8")
    with pytest.raises(SpecError, match="JSON array"):
        limits.load_sources(tmp_path)


def test_round18_bypasses_are_closed() -> None:
    """null interpretation / when, rules inside any_of, typed fixed values; placeholders need no test conditions."""
    tb_limit = {"id": "r1", "kind": "abs_max", "value": 3, "unit": "dB", "reference": 0}
    abs_power = verified_record("t", metric="tb_abs_power_accuracy", applies_to={"device_class": "A"}, limit=tb_limit,
                                evaluation="manual_required", test_conditions={"temperature": "room"})
    assert not problems_for(dict(abs_power, interpretation=dict(INTERPRETATION)))
    assert has(problems_for(dict(abs_power, interpretation=None)), "interpretation needs exactly")
    wrapped_eht = {"kind": "any_of", "options": [{"all_of": [eht_mask()]}]}
    assert has(problems_for(mask_record(wrapped_eht)), "eht_puncture masks apply")
    vht = {"id": "r1", "kind": "mask", "algorithm": "80p80", "zero_rule": False, "points": [[39, 0], [41, -20]],
           "absolute_limit": dict(ABSOLUTE)}
    wrapped_vht = verified_record("v", standard="11ac", metric="spectral_mask", applies_to={"segments": "80+80"},
                                  limit={"kind": "any_of", "options": [{"all_of": [vht]}]})
    assert has(problems_for(wrapped_vht), "VHT 80+80 mask is only allowed")
    assert has(problems_for(verified_record(limit={"id": "r1", "kind": "max", "value": -32, "unit": "dB",
                                                   "when": None})), "when must be")
    cfo = verified_record("c", metric="tb_residual_cfo", applies_to={"ppdu_format": ["HE_TB"]},
                          limit={"id": "r1", "kind": "abs_max", "value": 350, "unit": "Hz", "reference": 0},
                          test_conditions={"statistic": {"type": "ccdf", "percent": 99}})
    assert has(problems_for(cfo), "statistic has an invalid value")
    window = {"min": "tb_min_tx_power_threshold", "max": "p_max_mcs7_dbm", "min_inclusive": 1, "max_inclusive": 0}
    low = verified_record("l", metric="tb_low_power_evm", test_conditions={"tx_power_window": window})
    assert has(problems_for(low), "tx_power_window has an invalid value")
    good_window = dict(window, min_inclusive=True, max_inclusive=False)
    assert not problems_for(verified_record("l", metric="tb_low_power_evm",
                                            test_conditions={"tx_power_window": good_window}))
    placeholders = [gap_record("s", metric="min_sensitivity", reason="not_yet_verified", verification_id=None),
                    gap_record("w", metric="tb_low_power_evm", reason="not_yet_verified", verification_id=None)]
    assert not problems_for(*placeholders)
