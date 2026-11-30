"""Tests for qcom_cmp180_mcp.wlan: channel math, setting checks, IEEE 802.11-2024 limits and verdicts."""

import pytest

from qcom_cmp180_mcp.wlan import (EVM_LIMIT_DB, Check, center_frequency_mhz, judge_tx, overall_verdict,
                                  resolve_tx_settings)


@pytest.mark.parametrize(("band", "channel", "frequency"), [
    ("2.4", 1, 2412), ("2.4", 13, 2472), ("5", 36, 5180), ("5", 155, 5775), ("5", 177, 5885),
    ("6", 1, 5955), ("6", 2, 5935), ("6", 233, 7115),
])
def test_center_frequency(band: str, channel: int, frequency: int) -> None:
    """Channel numbers map to the IEEE center frequencies (Equations 19-87, 17-27, 27-148).

    Args:
        band: Band in GHz.
        channel: Channel number.
        frequency: Expected center frequency, MHz.
    """
    assert center_frequency_mhz(band, channel) == frequency


@pytest.mark.parametrize(("standard", "mcs", "rate", "modulation"), [
    ("11a", None, 6, "BPSK12"), ("11a", None, 9, "BPSK34"), ("11a", None, 54, "64Q34"),
    ("11n", 5, None, "64Q23"), ("11n", 7, None, "64Q56"), ("11ac", 8, None, "256Q34"),
    ("11ax", 0, None, "BPSK12"), ("11ax", 11, None, "1KQ56"), ("11ax", 12, None, "4KQ34"), ("11ax", 13, None, "4KQ56"),
])
def test_expected_modulation(standard: str, mcs: int | None, rate: int | None, modulation: str) -> None:
    """The requested rate or MCS gives the modulation code the CMP180 reports.

    Args:
        standard: Standard name.
        mcs: MCS or None.
        rate: Data rate or None.
        modulation: Expected modulation code.
    """
    bandwidth = 20 if standard != "11ac" else 80
    channel = 36 if bandwidth == 20 else 42
    settings = resolve_tx_settings("5", channel, bandwidth, standard, mcs, rate)
    assert settings.modulation == modulation


@pytest.mark.parametrize(("modulation", "limit"), [
    ("BPSK12", -5.0), ("BPSK34", -8.0), ("64Q34", -25.0), ("64Q56", -27.0), ("256Q56", -32.0), ("1KQ34", -35.0),
])
def test_evm_limits_match_ieee_tables(modulation: str, limit: float) -> None:
    """Spot checks against IEEE 802.11-2024 Tables 17-20, 19-22, 21-24 and 27-56.

    Args:
        modulation: Modulation code.
        limit: Limit from the IEEE table, dB.
    """
    assert EVM_LIMIT_DB[modulation] == limit


def test_resolved_settings() -> None:
    """A valid 11ax 80 MHz request is completed with the center frequency."""
    settings = resolve_tx_settings("5", 155, 80, "11ax", 7, None)
    assert settings.center_frequency_mhz == 5775
    assert settings.rate_mbps is None
    assert settings.spec.cmp180_standard == "HEOFdm"


@pytest.mark.parametrize(("arguments", "message"), [
    (("2.4", 1, 20, "11a", None, 6), "use 11g"),
    (("6", 1, 20, "11ac", 0, None), "not used in the 6 GHz band"),
    (("2.4", 3, 80, "11ax", 0, None), "allows bandwidths 20, 40 MHz"),
    (("5", 36, 40, "11ax", 0, None), "not a 40 MHz channel center"),
    (("5", 155, 20, "11ax", 0, None), "not a 20 MHz channel center"),
    (("5", 36, 20, "11a", 0, None), "uses a data rate"),
    (("5", 36, 20, "11a", None, 5.5), "needs rate_mbps"),
    (("5", 36, 20, "11ax", None, None), "needs mcs 0-13"),
    (("5", 36, 20, "11ax", 14, None), "needs mcs 0-13"),
    (("5", 36, 20, "11n", 8, None), "needs mcs 0-7"),
    (("5", 36, 20, "11ax", 0, 6), "not rate_mbps"),
    (("5", 36, 20, "11ac", 9, None), "Table 21-29"),
    (("5", 36, 20, "11be", 0, None), "not supported"),
])
def test_invalid_combinations(arguments: tuple[str, int, int, str, int | None, float | None], message: str) -> None:
    """Ambiguous or invalid requests are refused with what is allowed.

    Args:
        arguments: resolve_tx_settings arguments.
        message: Text the error must contain.
    """
    with pytest.raises(ValueError, match=message):
        resolve_tx_settings(*arguments)


def test_judge_pass_with_bench_values() -> None:
    """Bench values (HE20 MCS0 at 5785 MHz) pass: EVM -15.3 dB <= -5 dB, 1.4 ppm within 20 ppm."""
    settings = resolve_tx_settings("5", 157, 20, "11ax", 0, None)
    checks = judge_tx(settings, "BPSK12", -15.33, 8254.0, 1.43)
    assert [check.verdict for check in checks] == ["PASS", "PASS", "PASS"]
    assert checks[1].value == pytest.approx(8254.0 / 5785)
    assert "Table 27-56" in checks[0].reference
    assert overall_verdict(checks) == "PASS"


def test_judge_fail() -> None:
    """EVM above the limit and a frequency error beyond the tolerance fail."""
    settings = resolve_tx_settings("5", 157, 20, "11ax", 7, None)
    checks = judge_tx(settings, "64Q56", -15.3, 200e3, 1.0)
    assert [check.verdict for check in checks] == ["FAIL", "FAIL", "PASS"]
    assert overall_verdict(checks) == "FAIL"


def test_judge_2g4_tolerance_is_25_ppm() -> None:
    """In the 2.4 GHz band the tolerance is 25 ppm (18.4.7.4, 19.3.18.4, 27.3.21.3)."""
    settings = resolve_tx_settings("2.4", 6, 20, "11g", None, 54)
    checks = judge_tx(settings, "64Q34", -30.0, 22 * 2437.0, 22.0)
    assert checks[1].limit == "|x| <= 25"
    assert [check.verdict for check in checks] == ["PASS", "PASS", "PASS"]


def test_judge_modulation_mismatch() -> None:
    """When the DUT sends another modulation, EVM is not judged; the frequency items still are."""
    settings = resolve_tx_settings("5", 157, 20, "11ax", 7, None)
    checks = judge_tx(settings, "BPSK12", -15.3, 8254.0, 1.43)
    assert checks[0].verdict == "NOT JUDGED"
    assert "expected 64Q56" in checks[0].note
    assert overall_verdict(checks) == "NOT JUDGED"


@pytest.mark.parametrize(("mcs", "modulation"), [(12, "4KQ34"), (13, "4KQ56")])
def test_judge_4096_qam_evm_not_judged(mcs: int, modulation: str) -> None:
    """HE MCS 12 / 13 (4096-QAM): EVM is reported but not judged (no IEEE limit); the frequency items are judged.

    Args:
        mcs: HE MCS 12 or 13.
        modulation: Code the CMP180 reports for that MCS.
    """
    settings = resolve_tx_settings("5", 155, 80, "11ax", mcs, None)
    checks = judge_tx(settings, modulation, -40.1, 8254.0, 1.43)
    assert [check.verdict for check in checks] == ["NOT JUDGED", "PASS", "PASS"]
    assert checks[0].value == -40.1
    assert checks[0].limit == "none (no IEEE limit)"
    assert "vendor extension" in checks[0].note and "HE MCS 0-11" in checks[0].note
    assert overall_verdict(checks) == "NOT JUDGED"


def test_judge_4096_qam_frequency_still_fails() -> None:
    """A frequency error beyond the tolerance still fails an MCS 13 measurement."""
    settings = resolve_tx_settings("5", 157, 20, "11ax", 13, None)
    checks = judge_tx(settings, "4KQ56", -40.0, 200e3, 1.0)
    assert [check.verdict for check in checks] == ["NOT JUDGED", "FAIL", "PASS"]
    assert overall_verdict(checks) == "FAIL"


def test_judge_4096_qam_modulation_mismatch() -> None:
    """MCS 13 requested but the DUT sends 1024-QAM: the note says the DUT sent another modulation."""
    settings = resolve_tx_settings("5", 157, 20, "11ax", 13, None)
    checks = judge_tx(settings, "1KQ56", -36.0, 8254.0, 1.43)
    assert checks[0].verdict == "NOT JUDGED"
    assert "sent modulation 1KQ56, expected 4KQ56" in checks[0].note


def test_judge_missing_values() -> None:
    """Values the CMP180 did not return are NOT JUDGED with a note."""
    settings = resolve_tx_settings("5", 157, 20, "11ax", 0, None)
    checks = judge_tx(settings, "BPSK12", None, None, None)
    assert {check.verdict for check in checks} == {"NOT JUDGED"}
    assert all(check.note == "The CMP180 returned no value." for check in checks)


def test_overall_verdict_fail_wins() -> None:
    """FAIL wins over NOT JUDGED."""
    checks = [Check("a", 1.0, "dB", "", "FAIL", ""), Check("b", None, "dB", "", "NOT JUDGED", "")]
    assert overall_verdict(checks) == "FAIL"
