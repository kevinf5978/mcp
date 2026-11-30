"""WLAN RF parameters (band, channel, bandwidth, standard, rate) and IEEE 802.11 TX limits and verdicts.

Everything here comes from IEEE Std 802.11-2024 (limits and clause numbers only; no standard text is shipped):
- Channel center frequency: Equations (19-87) for 2.4 GHz, (17-27) / (19-88) for 5 GHz, (27-148) for 6 GHz.
  Valid channel numbers per bandwidth: Table E-4 (global operating classes); `channel` is the channel center.
- EVM (relative constellation error): Tables 17-20, 19-22, 21-24 and 27-56 (HE SU column). The limit depends only
  on modulation and coding rate, and the values agree between the tables, so one table keyed by modulation is used.
  The equations (17-28) / (19-89) average over all subcarriers, so "EVM all carriers" is judged.
- Center frequency and symbol clock tolerance: 17.3.9.5 / 17.3.9.6, 18.4.7.4 / 18.4.7.5, 19.3.18.4 / 19.3.18.6,
  21.3.17.3, 27.3.21.3.
First version: OFDM standards, one spatial stream, no DCM (user default 2026-11-27, DESIGN §11).
HE MCS 12 / 13 (4096-QAM) are accepted (user 2026-11-30) although IEEE 802.11-2024 defines HE MCS 0-11 only:
they are a vendor extension, so EVM has no IEEE limit and is not judged; the frequency items are judged as usual.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace

IEEE = "IEEE 802.11-2024"
MIN_PPDUS = 20
MIN_DATA_SYMBOLS = 16
# Modulation codes as the CMP180 reports them (Mod_Type of MODulation:AVERage?, e.g. "BPSK12" = BPSK rate 1/2).
# 4096-QAM: 4KQ34 / 4KQ56 as listed in RsCMPX_WlanMeas enum ModulationTypeD (not yet seen on the bench).
MCS_MODULATIONS = ("BPSK12", "QPSK12", "QPSK34", "16Q12", "16Q34", "64Q23", "64Q34", "64Q56",
                   "256Q34", "256Q56", "1KQ34", "1KQ56", "4KQ34", "4KQ56")
IEEE_MAX_HE_MCS = 11
LEGACY_RATE_MODULATIONS = {6: "BPSK12", 9: "BPSK34", 12: "QPSK12", 18: "QPSK34", 24: "16Q12", 36: "16Q34",
                           48: "64Q23", 54: "64Q34"}
EVM_LIMIT_DB = {"BPSK12": -5.0, "BPSK34": -8.0, "QPSK12": -10.0, "QPSK34": -13.0, "16Q12": -16.0, "16Q34": -19.0,
                "64Q23": -22.0, "64Q34": -25.0, "64Q56": -27.0, "256Q34": -30.0, "256Q56": -32.0,
                "1KQ34": -35.0, "1KQ56": -35.0}
CHANNELS: dict[tuple[str, int], tuple[int, ...]] = {
    ("2.4", 20): tuple(range(1, 14)),
    ("2.4", 40): tuple(range(3, 12)),
    ("5", 20): (*range(36, 65, 4), *range(100, 145, 4), *range(149, 178, 4)),
    ("5", 40): (38, 46, 54, 62, 102, 110, 118, 126, 134, 142, 151, 159, 167, 175),
    ("5", 80): (42, 58, 106, 122, 138, 155, 171),
    ("5", 160): (50, 114, 163),
    ("6", 20): (2, *range(1, 234, 4)),
    ("6", 40): tuple(range(3, 228, 8)),
    ("6", 80): tuple(range(7, 216, 16)),
    ("6", 160): tuple(range(15, 208, 32)),
}


@dataclass(frozen=True)
class StandardSpec:
    """What one standard allows and where its limits come from.

    Attributes:
        cmp180_standard: CMP180 `ISIGnal:STANdard` value.
        bandwidths_mhz: Band -> allowed bandwidths; bands not listed are not allowed.
        max_mcs: Highest MCS for one spatial stream; None for standards that use legacy rates (Mbit/s).
            11ax allows 12 / 13 (4096-QAM vendor extension) beyond the IEEE HE MCS 0-11.
        evm_reference: Clause and table of the EVM limit.
        tolerance_ppm: Band -> center frequency and symbol clock tolerance, ppm.
        tolerance_reference: Clauses of the tolerances.
    """

    cmp180_standard: str
    bandwidths_mhz: dict[str, tuple[int, ...]]
    max_mcs: int | None
    evm_reference: str
    tolerance_ppm: dict[str, float]
    tolerance_reference: str


STANDARDS = {
    "11a": StandardSpec("LOFDm", {"5": (20,)}, None, "17.3.9.7.4, Table 17-20", {"5": 20.0}, "17.3.9.5, 17.3.9.6"),
    "11g": StandardSpec("LOFDm", {"2.4": (20,)}, None, "18.4.7.1 -> 17.3.9.7.4, Table 17-20", {"2.4": 25.0},
                        "18.4.7.4, 18.4.7.5"),
    "11n": StandardSpec("HTOFdm", {"2.4": (20, 40), "5": (20, 40)}, 7, "19.3.18.7.3, Table 19-22",
                        {"2.4": 25.0, "5": 20.0}, "19.3.18.4, 19.3.18.6"),
    "11ac": StandardSpec("VHTofdm", {"5": (20, 40, 80, 160)}, 9, "21.3.17.4.3, Table 21-24", {"5": 20.0},
                         "21.3.17.3"),
    "11ax": StandardSpec("HEOFdm", {"2.4": (20, 40), "5": (20, 40, 80, 160), "6": (20, 40, 80, 160)}, 13,
                         "27.3.21.4.3, Table 27-56 (HE SU PPDU)", {"2.4": 25.0, "5": 20.0, "6": 20.0}, "27.3.21.3"),
}


@dataclass(frozen=True)
class TxSettings:  # pylint: disable=too-many-instance-attributes  # one attribute per resolved setting
    """Checked TX settings for one measurement.

    Attributes:
        band: "2.4", "5" or "6" (GHz).
        channel: IEEE channel number of the channel center.
        bandwidth_mhz: 20, 40, 80 or 160.
        standard: "11a", "11g", "11n", "11ac" or "11ax".
        mcs: MCS for 11n / 11ac / 11ax, else None.
        rate_mbps: Data rate for 11a / 11g, else None.
        center_frequency_mhz: Channel center frequency.
        modulation: Expected modulation code, e.g. "BPSK12".
    """

    band: str
    channel: int
    bandwidth_mhz: int
    standard: str
    mcs: int | None
    rate_mbps: int | None
    center_frequency_mhz: int
    modulation: str

    @property
    def spec(self) -> StandardSpec:
        """Return the standard's limits and references.

        Returns:
            StandardSpec: Entry of STANDARDS.
        """
        return STANDARDS[self.standard]


@dataclass(frozen=True)
class Check:
    """One judged (or reported) TX result.

    Attributes:
        item: Result name.
        value: Measured value; None when the CMP180 returned no value.
        unit: Unit of value and limit.
        limit: Limit text, e.g. "<= -5 dB" or "|x| <= 20 ppm".
        verdict: "PASS", "FAIL" or "NOT JUDGED".
        reference: IEEE clause of the limit.
        note: Why the item was not judged, or extra information.
    """

    item: str
    value: float | None
    unit: str
    limit: str
    verdict: str
    reference: str
    note: str = ""


def center_frequency_mhz(band: str, channel: int) -> int:
    """Return the channel center frequency.

    Args:
        band: "2.4", "5" or "6".
        channel: IEEE channel number.

    Returns:
        int: Frequency in MHz (6 GHz channel 2 is 5935 MHz, starting frequency 5.925 GHz).
    """
    if band == "2.4":
        return 2407 + 5 * channel
    if band == "5":
        return 5000 + 5 * channel
    return 5935 if channel == 2 else 5950 + 5 * channel


def resolve_tx_settings(  # pylint: disable=too-many-arguments,too-many-positional-arguments  # = tool inputs
    band: str, channel: int, bandwidth_mhz: int, standard: str, mcs: int | None, rate_mbps: float | None
) -> TxSettings:
    """Check a TX setting combination against IEEE 802.11 and complete it.

    Args:
        band: "2.4", "5" or "6" (GHz).
        channel: IEEE channel number of the channel center.
        bandwidth_mhz: Channel bandwidth.
        standard: "11a", "11g", "11n", "11ac" or "11ax".
        mcs: MCS (11n / 11ac / 11ax); must be None for 11a / 11g.
        rate_mbps: Data rate (11a / 11g); must be None for the others.

    Returns:
        TxSettings: The checked settings with center frequency and expected modulation.

    Raises:
        ValueError: The combination is not valid; the message lists what is allowed.
    """
    if standard not in STANDARDS:
        raise ValueError(f"standard {standard!r} is not supported. Use one of: {', '.join(STANDARDS)}.")
    spec = STANDARDS[standard]
    if band not in spec.bandwidths_mhz:
        raise ValueError(f"{standard} is not used in the {band} GHz band. {standard} bands: "
                         f"{', '.join(spec.bandwidths_mhz)} GHz." + (" For OFDM at 2.4 GHz use 11g."
                                                                     if standard == "11a" else ""))
    if bandwidth_mhz not in spec.bandwidths_mhz[band]:
        raise ValueError(f"{standard} in the {band} GHz band allows bandwidths "
                         f"{', '.join(str(width) for width in spec.bandwidths_mhz[band])} MHz, not {bandwidth_mhz}.")
    channels = CHANNELS[(band, bandwidth_mhz)]
    if channel not in channels:
        raise ValueError(f"channel {channel} is not a {bandwidth_mhz} MHz channel center in the {band} GHz band "
                         f"(IEEE 802.11-2024 Table E-4). Valid: {', '.join(str(number) for number in channels)}.")
    return TxSettings(band=band, channel=channel, bandwidth_mhz=bandwidth_mhz, standard=standard,
                      mcs=mcs if spec.max_mcs is not None else None,
                      rate_mbps=None if spec.max_mcs is not None else _legacy_rate(standard, mcs, rate_mbps),
                      center_frequency_mhz=center_frequency_mhz(band, channel),
                      modulation=_modulation(standard, spec, bandwidth_mhz, mcs, rate_mbps))


def _legacy_rate(standard: str, mcs: int | None, rate_mbps: float | None) -> int:
    """Return the 11a / 11g data rate after checking it.

    Args:
        standard: "11a" or "11g".
        mcs: Must be None.
        rate_mbps: Requested data rate.

    Returns:
        int: Rate in Mbit/s.

    Raises:
        ValueError: An MCS was given, or the rate is missing or not an OFDM rate.
    """
    if mcs is not None:
        raise ValueError(f"{standard} uses a data rate (rate_mbps), not an MCS.")
    if rate_mbps is None or rate_mbps not in LEGACY_RATE_MODULATIONS:
        raise ValueError(f"{standard} needs rate_mbps, one of: {', '.join(map(str, LEGACY_RATE_MODULATIONS))}.")
    return int(rate_mbps)


def _modulation(standard: str, spec: StandardSpec, bandwidth_mhz: int, mcs: int | None,
                rate_mbps: float | None) -> str:
    """Return the expected modulation code after checking the rate or MCS.

    Args:
        standard: Standard name.
        spec: Its StandardSpec.
        bandwidth_mhz: Channel bandwidth (11ac 20 MHz MCS 9 with one stream is not valid).
        mcs: Requested MCS.
        rate_mbps: Requested data rate.

    Returns:
        str: Modulation code, e.g. "64Q56".

    Raises:
        ValueError: The rate or MCS is missing, out of range or not valid for this bandwidth.
    """
    if spec.max_mcs is None:
        return LEGACY_RATE_MODULATIONS[_legacy_rate(standard, mcs, rate_mbps)]
    if rate_mbps is not None:
        raise ValueError(f"{standard} uses an MCS (mcs), not rate_mbps.")
    if mcs is None or not 0 <= mcs <= spec.max_mcs:
        raise ValueError(f"{standard} needs mcs 0-{spec.max_mcs} (one spatial stream).")
    if standard == "11ac" and bandwidth_mhz == 20 and mcs == 9:
        raise ValueError("11ac 20 MHz MCS 9 with one spatial stream is not valid (IEEE 802.11-2024 Table 21-29).")
    return MCS_MODULATIONS[mcs]


def judge_tx(settings: TxSettings, modulation: str | None, evm_all_db: float | None,
             freq_error_hz: float | None, clock_error_ppm: float | None) -> list[Check]:
    """Judge EVM, center frequency error and symbol clock error against the IEEE limits.

    EVM of HE MCS 12 / 13 (4096-QAM) is NOT JUDGED: IEEE 802.11-2024 has no HE limit for it.

    Args:
        settings: Checked TX settings.
        modulation: Modulation code the CMP180 detected; EVM is judged only when it equals the expected one.
        evm_all_db: EVM over all subcarriers, dB.
        freq_error_hz: Center frequency error, Hz.
        clock_error_ppm: Symbol clock error, ppm.

    Returns:
        list[Check]: EVM, center frequency error and symbol clock error.
    """
    spec = settings.spec
    evm_limit = EVM_LIMIT_DB.get(settings.modulation)
    if evm_limit is None:
        evm = Check("EVM (all carriers)", evm_all_db, "dB", "none (no IEEE limit)", "NOT JUDGED",
                    f"{IEEE} {spec.evm_reference}",
                    f"HE MCS {settings.mcs} (4096-QAM) is a vendor extension: IEEE 802.11-2024 defines HE MCS "
                    f"0-{IEEE_MAX_HE_MCS} only and has no EVM limit for it, so EVM is reported, not judged.")
    else:
        evm = Check("EVM (all carriers)", evm_all_db, "dB", f"<= {evm_limit:g}",
                    _verdict(evm_all_db, lambda value: value <= evm_limit), f"{IEEE} {spec.evm_reference}")
    if modulation != settings.modulation:
        evm = replace(evm, verdict="NOT JUDGED",
                      note=f"The DUT sent modulation {modulation}, expected {settings.modulation} for the requested "
                           "rate; check the DUT TX settings.")
    tolerance = spec.tolerance_ppm[settings.band]
    in_tolerance: Callable[[float], bool] = lambda value: abs(value) <= tolerance  # noqa: E731
    freq_error_ppm = None if freq_error_hz is None else freq_error_hz / settings.center_frequency_mhz
    freq_note = "" if freq_error_hz is None else f"{freq_error_hz:.1f} Hz at {settings.center_frequency_mhz} MHz"
    checks = [
        evm,
        Check("Center frequency error", freq_error_ppm, "ppm", f"|x| <= {tolerance:g}",
              _verdict(freq_error_ppm, in_tolerance), f"{IEEE} {spec.tolerance_reference}", freq_note),
        Check("Symbol clock error", clock_error_ppm, "ppm", f"|x| <= {tolerance:g}",
              _verdict(clock_error_ppm, in_tolerance), f"{IEEE} {spec.tolerance_reference}"),
    ]
    return [replace(check, note="The CMP180 returned no value.") if check.value is None else check
            for check in checks]


def overall_verdict(checks: list[Check]) -> str:
    """Combine item verdicts: any FAIL -> FAIL, else any NOT JUDGED -> NOT JUDGED, else PASS.

    Args:
        checks: Judged items.

    Returns:
        str: "PASS", "FAIL" or "NOT JUDGED".
    """
    verdicts = {check.verdict for check in checks}
    if "FAIL" in verdicts:
        return "FAIL"
    return "NOT JUDGED" if "NOT JUDGED" in verdicts else "PASS"


def _verdict(value: float | None, passes: Callable[[float], bool]) -> str:
    """Return the verdict of one value.

    Args:
        value: Measured value; None when the CMP180 returned none.
        passes: Returns True when the value meets the limit.

    Returns:
        str: "PASS", "FAIL", or "NOT JUDGED" without a value.
    """
    if value is None:
        return "NOT JUDGED"
    return "PASS" if passes(value) else "FAIL"
