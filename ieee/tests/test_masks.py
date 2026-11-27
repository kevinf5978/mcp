"""Hand-anchored tests of the stage-2 mask algorithms (masks.py) and their use through evaluate.py.

Each expected value was computed by hand from docs/LIMITS_JSON_SCHEMA_0_2.md section 5 and the numbers of the
original example figures (802.11-2024 Figure 27-62, 802.11be-2024 Figures 36-66 / 36-68 / 36-70); the comment next to
each value shows the arithmetic. Levels are dBr unless the test says dBm/MHz.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from ieee80211_spec import masks
from ieee80211_spec.evaluate import evaluate
from ieee80211_spec.limits import validate_dataset
from tests.test_limits import ABSOLUTE, INTERPRETATION, dataset, verified_record

BW80: list[list[float]] = [[39.5, 0], [40.5, -20], [80, -28], [120, -40]]
BW160: list[list[float]] = [[79.5, 0], [80.5, -20], [160, -28], [240, -40]]
CASES = {"edge": {"points": [[0, 0], [0.5, -20], ["M/2", -28]], "M": "occupied_span"},
         "non_edge_ge40": {"points": [[0, 0], [0.5, -20], ["M/2", -25]], "M": "adjacent_contiguous_occupied"},
         "non_edge_20": {"points": [[0, 0], [0.5, -20], [10, -23], [19.5, -20], [20, 0]]}}


def eht_mask(base: list[list[float]]) -> dict[str, Any]:
    """Return an eht_puncture requirement with the given interim (base) points."""
    return {"id": "r1", "kind": "mask", "algorithm": "eht_puncture", "base_points": base, "cases": CASES,
            "absolute_limit": dict(ABSOLUTE)}


def he_mask(algorithm: str, **extra: Any) -> dict[str, Any]:
    """Return an 80 MHz HE mask requirement (he_puncture or 80p80)."""
    return {"id": "r1", "kind": "mask", "algorithm": algorithm, "points": BW80, "absolute_limit": dict(ABSOLUTE),
            **extra}


def segments(*pairs: tuple[float, float]) -> list[tuple[Decimal, Decimal]]:
    """Return punctured segments as decimals."""
    return [(Decimal(str(low)), Decimal(str(high))) for low, high in pairs]


def eht_dbr(base: list[list[float]], punctured: list[tuple[float, float]], bandwidth: int, frequency: float) -> float:
    """Return the eht_puncture level at a frequency offset."""
    return float(masks.eht_puncture_dbr(eht_mask(base), Decimal(str(frequency)), segments(*punctured),
                                        Decimal(bandwidth)))


@pytest.mark.parametrize(("frequency", "expected"), [
    (-50, -28),           # edge: d = -20 - (-50) = 30 = M/2 (M = 60) -> -28; interim(50) = -21.92 is higher
    (-80, -28),           # edge held at -28; interim(80) = -28
    (-100, -34),          # edge -28; interim(100) = -28 - 12 * 20 / 40 = -34 is lower
    (-20.2, -8),          # edge d = 0.2: -20 * 0.2 / 0.5 = -8; interim(20.2) = 0
    (-30, -22.5763),      # edge d = 10: -20 - 8 * 9.5 / 29.5
    (45, -21.2203),       # other side, edge d = 5: -20 - 8 * 4.5 / 29.5; interim(45) = -20.911
    (70, -28),            # edge d = 30 -> -28; interim(70) = -25.975
    (0, 0),               # inside the occupied span: interim only
])
def test_eht_edge_puncture_figure_36_66(frequency: float, expected: float) -> None:
    """80 MHz, lowest 20 MHz punctured: occupied span -20..40 (M = 60), the edge mask applies on both sides."""
    assert eht_dbr(BW80, [(-40, -20)], 80, frequency) == pytest.approx(expected, abs=1e-3)


@pytest.mark.parametrize(("frequency", "expected"), [
    (-10, -23),           # offset 10 from the lower edge -> -23
    (-15, -21.4211),      # offset 5: -20 - 3 * 4.5 / 9.5
    (-19.5, -20),         # offset 0.5
    (-0.5, -20),          # offset 19.5
    (-19.8, -8),          # offset 0.2: -20 * 0.2 / 0.5
    (0, 0),               # offset 20 -> 0 dBr, interim 0
    (-30, 0),             # outside the punctured segment: interim(30) = 0
])
def test_eht_non_edge_20_figure_36_70(frequency: float, expected: float) -> None:
    """80 MHz with the second lowest 20 MHz punctured (non-edge single 20 MHz case)."""
    assert eht_dbr(BW80, [(-20, 0)], 80, frequency) == pytest.approx(expected, abs=1e-3)


@pytest.mark.parametrize(("frequency", "expected"), [
    (-20, -22.4684),      # low edge: offset 20 = M/2 (M = 40) -> -25; high edge: -20 - 5 * 19.5 / 39.5 (M = 80); max
    (-26.6, -23.3038),    # low: -20 - 5 * 12.9 / 19.5 = -23.3077; high: -20 - 5 * 26.1 / 39.5 = -23.3038; max
    (-39.8, -8),          # low offset 0.2 -> -8; high offset 39.8 -> -24.975; max
])
def test_eht_non_edge_ge40_figure_36_68(frequency: float, expected: float) -> None:
    """160 MHz with the second lowest 40 MHz punctured: each edge has its own M (40 below, 80 above)."""
    assert eht_dbr(BW160, [(-40, 0)], 160, frequency) == pytest.approx(expected, abs=1e-3)


@pytest.mark.parametrize(("bandwidth", "punctured", "frequency", "expected"), [
    (80, (20, 40), 30, -20),       # d = 10 from the occupied boundary 20 -> min(interim 0, -20)
    (80, (20, 40), 20.5, -20),     # d = 0.5 (inclusive)
    (80, (20, 40), 20.2, 0),       # d = 0.2 < 0.5 -> interim(20.2) = 0 (the figure's slope is not adopted)
    (80, (20, 40), 39.8, -20),     # ruling B: the PPDU edge 40 is not a boundary, d = 19.8
    (80, (20, 40), 40, -20),       # at the PPDU edge, still inside the segment
    (80, (20, 40), 40.25, -15),    # outside the PPDU: interim(40.25) = -20 * 0.75 / 1
    (80, (20, 40), -30, 0),        # not punctured -> interim
    (80, (-40, -20), -39.8, -20),  # lower PPDU edge, d = 19.8 from -20
    (80, (-40, -20), -20.3, 0),    # d = 0.3
    (160, (-20, 0), -10, -20),     # non-edge segment: both boundaries count
    (160, (-20, 0), -0.3, 0),      # d = 0.3 from 0
    (160, (-20, 0), -19.6, 0),     # d = 0.4 from -20
])
def test_he_puncture_figure_27_62(bandwidth: int, punctured: tuple[float, float], frequency: float,
                                  expected: float) -> None:
    """HE puncturing: -20 dBr from 0.5 MHz inside the punctured segment, measured from occupied boundaries only."""
    points = BW80 if bandwidth == 80 else BW160
    level = masks.he_puncture_dbr(he_mask("he_puncture", points=points), Decimal(str(frequency)),
                                  segments(punctured), Decimal(bandwidth))
    assert float(level) == pytest.approx(expected, abs=1e-9)


@pytest.mark.parametrize(("frequency", "expected"), [
    (0, -24.9897),        # rule 2: m1 = m2 = -28 -> -28 + 10 log10(2)
    (-100, 0),            # rule 1: m1 = interim(20) = 0
    (-79, 0),             # rule 1 inside segment 1
    (-160, -28),          # rule 3: m1 = -28, m2 = -40 (not > -40, so not rule 2) -> max
    (-39, -20.0539),      # rule 2: m1 = -20 - 8 * 0.5 / 39.5 = -20.1013, m2 = -28 - 12 * 39 / 40 = -39.7
    (-39.5, -19.9553),    # no rule at the point (m1 = -20); rule 2 starts right of it: 10 log10(10^-2 + 10^-3.985)
    (-40, -9.9776),       # undefined: interpolate (-40.5, 0 by rule 1) .. (-39.5, -19.9553): half way
    (-40.25, -4.9888),    # a quarter of the way
])
def test_he_80p80(frequency: float, expected: float) -> None:
    """HE 80+80 with segment centres -80 / +80 MHz: rules 1-3, analytic end points for the undefined region."""
    level = masks.p80_dbr(he_mask("80p80", zero_rule=True), Decimal(str(frequency)), (Decimal(-80), Decimal(80)))
    assert float(level) == pytest.approx(expected, abs=1e-3)


def test_mask_limit_applies_the_absolute_limit() -> None:
    """The absolute limit (-39 dBm/MHz at any offset) still applies with puncturing and 80+80."""
    eht = eht_mask(BW80)
    context = {"punctured": segments((-40, -20)), "bandwidth": Decimal(80)}
    assert masks.mask_limit(eht, Decimal(-100), Decimal(0), context) == Decimal(-34)
    assert masks.mask_limit(eht, Decimal(-100), Decimal(-10), context) == Decimal(-39)  # max(-44, -39)
    p80 = he_mask("80p80", zero_rule=True)
    centers = {"centers": (Decimal(-80), Decimal(80))}
    assert masks.mask_limit(p80, Decimal(-160), Decimal(-20), centers) == Decimal(-39)  # max(-48, -39)


EHT_RECORD = verified_record("11be.mask.5g.bw80.punct", standard="11be", metric="spectral_mask",
                             applies_to={"band_ghz": [5], "bandwidth_mhz": [80], "puncturing": True},
                             limit=eht_mask(BW80), interpretation=dict(INTERPRETATION))
P80_RECORD = verified_record("11ax.mask.5g.80p80", metric="spectral_mask",
                             applies_to={"band_ghz": [5], "segments": "80+80"},
                             limit=he_mask("80p80", zero_rule=True),
                             test_conditions={"regulatory": "noncontiguous_80p80_allowed"})
EHT_CONDITIONS = {"band_ghz": 5, "bandwidth_mhz": 80, "puncturing": True}


def run_mask(record: dict[str, Any], conditions: dict[str, Any], evidence: list[Any], **geometry: Any) -> Any:
    """Evaluate a mask query on a validated one-record dataset."""
    data = dataset(record)
    assert not validate_dataset(data)
    query = {"standard": record["standard"], "metric": "spectral_mask", "conditions": conditions, **geometry}
    return evaluate(data, query, evidence)


def test_evaluate_eht_puncture() -> None:
    """Spectrum points are judged against the punctured mask; the hand limit at 45 MHz is -21.2203 dBm/MHz."""
    def judged(spectrum: list[list[Any]], reference: float = 0) -> str:
        """Return the result for one measurement with the lowest 20 MHz punctured."""
        evidence = [{"reference_dbm_per_mhz": reference, "spectrum": spectrum}]
        return run_mask(EHT_RECORD, EHT_CONDITIONS, evidence, punctured_mhz=[[-40, -20]]).result

    assert judged([[-50, -28], [45, -21.3], [0, 0]]) == "pass"
    assert judged([[45, -21.2]]) == "fail"
    assert judged([[-50, -27.9]]) == "fail"
    assert judged([[-100, -39]], reference=-10) == "pass"     # max(-10 - 34, -39) = -39
    assert judged([[-100, -38.9]], reference=-10) == "fail"
    assert judged([["x", -50], [None, 1]]) == "unknown"
    assert judged([[-50, -28], ["x", -50]]) == "unknown"    # a passing point does not cover an invalid one
    assert judged([[-50, -27.9], ["x", -50]]) == "fail"
    assert judged([]) == "unknown"
    merged =run_mask(EHT_RECORD, EHT_CONDITIONS, [{"reference_dbm_per_mhz": 0, "spectrum": [[-60, -28]]}],
                      punctured_mhz=[[-40, -20], [-20, 0]])
    assert merged.result == "pass"   # merged edge segment -40..0: M = 40, d = 60 - 0 >= M/2 -> -28


@pytest.mark.parametrize(("geometry", "conditions", "missing"), [
    ({}, EHT_CONDITIONS, "punctured_mhz"),
    ({"punctured_mhz": [[-40, -10]]}, EHT_CONDITIONS, "punctured_mhz"),               # off the 20 MHz grid
    ({"punctured_mhz": [[-40, 0], [-20, 20]]}, EHT_CONDITIONS, "punctured_mhz"),      # overlap
    ({"punctured_mhz": [[-40, 0], [0, 40]]}, EHT_CONDITIONS, "punctured_mhz"),        # nothing occupied
    ({"punctured_mhz": [[-60, -40]]}, EHT_CONDITIONS, "punctured_mhz"),               # outside the channel
    ({"punctured_mhz": [[-40, True]]}, EHT_CONDITIONS, "punctured_mhz"),
])
def test_invalid_puncturing_is_a_missing_condition(geometry: dict[str, Any], conditions: dict[str, Any],
                                                   missing: str) -> None:
    """Absent or invalid puncturing geometry is reported as the query field to give, with the reason."""
    result = run_mask(EHT_RECORD, conditions, [], **geometry)
    assert (result.result, result.missing, result.record_id) == ("missing_condition", [missing], EHT_RECORD["id"])
    assert result.details


def test_evaluate_80p80_and_its_geometry() -> None:
    """80+80 needs two segment centres more than 80 MHz apart; the limit at 0 MHz is -24.9897 dBm/MHz."""
    conditions = {"band_ghz": 5, "segments": "80+80"}
    evidence = [{"settings": {"regulatory": "noncontiguous_80p80_allowed"}, "reference_dbm_per_mhz": 0,
                 "spectrum": [[0, -25], [-100, 0], [-40, -10]]}]
    assert run_mask(P80_RECORD, conditions, evidence, segment_centers_mhz=[-80, 80]).result == "pass"
    evidence[0]["spectrum"] = [[0, -24.9]]
    assert run_mask(P80_RECORD, conditions, evidence, segment_centers_mhz=[-80, 80]).result == "fail"
    for centers in (None, [0, 80], [-80], [-80, "80"]):
        geometry = {} if centers is None else {"segment_centers_mhz": centers}
        result = run_mask(P80_RECORD, conditions, evidence, **geometry)
        assert (result.result, result.missing) == ("missing_condition", ["segment_centers_mhz"]), centers


def test_unjudgeable_80p80_point_is_unknown_not_skipped() -> None:
    """Codex round 22: with these (valid, synthetic) points no rule holds at -160 MHz alone (m1 = -20, m2 = -40) while
    rule 3 holds on both sides, so the point cannot be judged; it must make the measurement unknown, not be skipped."""
    record = dict(P80_RECORD, limit=he_mask("80p80", zero_rule=True,
                                            points=[[39.5, 0], [40.5, -30], [80, -20], [120, -40]]))
    conditions = {"band_ghz": 5, "segments": "80+80"}

    def judged(spectrum: list[list[float]]) -> str:
        """Return the result for one 80+80 measurement with centres -80 / +80 MHz."""
        evidence = [{"settings": {"regulatory": "noncontiguous_80p80_allowed"}, "reference_dbm_per_mhz": 0,
                     "spectrum": spectrum}]
        return run_mask(record, conditions, evidence, segment_centers_mhz=[-80, 80]).result

    assert judged([[-160, -19]]) == "unknown"
    assert judged([[-160, -19], [-80, 0]]) == "unknown"          # -80 MHz: rule 1 -> 0 dBr, passes
    assert judged([[-160, -19], [-150, 0]]) == "fail"            # -150 MHz: max(-30 + 10 * 29.5 / 39.5, -40) = -22.53


def test_puncturing_needs_a_supported_bandwidth() -> None:
    """A query without conditions, or with a bandwidth that is not a channel width, gives missing_condition."""
    record = dict(EHT_RECORD, applies_to={})
    data = dataset(record)
    assert not validate_dataset(data)
    base = {"standard": "11be", "metric": "spectral_mask", "punctured_mhz": [[0, 20]]}
    for query in (base, dict(base, conditions={"bandwidth_mhz": 1e100}), dict(base, conditions={"bandwidth_mhz": 60})):
        result = evaluate(data, query, [])
        assert (result.result, result.missing) == ("missing_condition", ["bandwidth_mhz"]), query


def test_evaluate_he_puncture_at_the_ppdu_edge() -> None:
    """HE 80 MHz with the highest 20 MHz punctured (Fig 27-62 configuration), ruling B: -20 dBr up to the PPDU edge."""
    record = verified_record("11ax.mask.5g.bw80.punct", metric="spectral_mask",
                             applies_to={"band_ghz": [5], "bandwidth_mhz": [80], "puncturing": True},
                             limit=he_mask("he_puncture"), interpretation=dict(INTERPRETATION))
    conditions = {"band_ghz": 5, "bandwidth_mhz": 80, "puncturing": True}

    def judged(spectrum: list[list[float]]) -> str:
        """Return the result for one measurement with 20..40 MHz punctured."""
        evidence = [{"reference_dbm_per_mhz": 0, "spectrum": spectrum}]
        return run_mask(record, conditions, evidence, punctured_mhz=[[20, 40]]).result

    assert judged([[39.8, -20], [20.2, 0], [40.25, -15]]) == "pass"
    assert judged([[39.8, -19.9]]) == "fail"
    assert judged([[40.25, -14.9]]) == "fail"
