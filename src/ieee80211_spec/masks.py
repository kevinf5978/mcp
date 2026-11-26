"""Spectral mask geometry of schema 0.2 (docs/LIMITS_JSON_SCHEMA_0_2.md section 5), in decimal arithmetic.

The functions take inputs already validated by evaluate.py (Decimal frequencies, merged punctured segments) and
return dBr, relative to the signal's maximum spectral density. Frequencies are in MHz:
- plain / he_puncture / eht_puncture: signed offset from the channel centre;
- 80p80: a frequency in the same frame as the two segment centres.
The user's 2026-11-25 readings are built in: for EHT puncturing, dB-domain interpolation, each punctured segment with
its own case, the maximum where several puncture masks apply, then the minimum with the interim mask; for HE
puncturing, the 0.5 MHz distance counts only from boundaries with occupied subchannels.
"""
from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any

Points = list[tuple[Decimal, Decimal]]
Segments = list[tuple[Decimal, Decimal]]
NEG20, NEG40 = Decimal(-20), Decimal(-40)


def to_dec(value: Any) -> Decimal:
    """Convert a validated JSON number (int or float) to a Decimal of its written form."""
    return Decimal(repr(value)) if isinstance(value, float) else Decimal(value)


def breakpoints(raw: list[Any], m_value: Decimal | None = None) -> Points:
    """Return mask breakpoints as decimals.

    Args:
        raw: Points as {"offset_mhz", "dbr"} objects or [offset, dbr] pairs.
        m_value: The case's M, used for an offset "M/2" (EHT puncturing).

    Returns:
        (offset, dbr) pairs in the record's order.

    Raises:
        ValueError: When an "M/2" offset has no M.
    """
    points = []
    for point in raw:
        offset, dbr = (point["offset_mhz"], point["dbr"]) if isinstance(point, dict) else (point[0], point[1])
        if offset == "M/2":
            if m_value is None:
                raise ValueError("an M/2 breakpoint needs M")
            points.append((m_value / 2, to_dec(dbr)))
        else:
            points.append((to_dec(offset), to_dec(dbr)))
    return points


def interim_dbr(points: Points, offset: Decimal) -> Decimal:
    """Piecewise-linear mask in dB: 0 dBr before the first point, end points included, held after the last point.

    Args:
        points: Breakpoints with increasing offsets.
        offset: Non-negative distance from the curve's origin.

    Returns:
        The level in dBr.
    """
    if offset < points[0][0]:
        return Decimal(0)
    for (low_offset, low_dbr), (high_offset, high_dbr) in zip(points, points[1:]):
        if low_offset <= offset <= high_offset:
            return low_dbr + (high_dbr - low_dbr) * (offset - low_offset) / (high_offset - low_offset)
    return points[-1][1]


def he_puncture_dbr(requirement: dict[str, Any], frequency: Decimal, punctured: Segments,
                     bandwidth: Decimal) -> Decimal:
    """HE preamble puncturing: at least 0.5 MHz inside a punctured segment the mask is min(interim, -20 dBr).

    The distance is measured from the segment's boundaries with occupied subchannels only; a boundary at the PPDU edge
    does not count (user ruling 2026-11-25, contract rev 7).

    Args:
        requirement: The he_puncture requirement.
        frequency: Signed offset from the channel centre.
        punctured: Merged punctured segments (low, high) relative to the centre, not covering the whole channel.
        bandwidth: Channel bandwidth in MHz.

    Returns:
        The level in dBr.
    """
    half = bandwidth / 2
    base = interim_dbr(breakpoints(requirement["points"]), abs(frequency))
    for low, high in punctured:
        if low <= frequency <= high:
            inner_edges = [edge for edge in (low, high) if -half < edge < half]
            if min(abs(frequency - edge) for edge in inner_edges) >= Decimal("0.5"):
                return min(base, NEG20)
            return base
    return base


def occupied_segments(punctured: Segments, half: Decimal) -> Segments:
    """Return the occupied intervals of the channel [-half, half] between the merged punctured segments."""
    intervals, start = [], -half
    for low, high in punctured:
        if low > start:
            intervals.append((start, low))
        start = high
    if start < half:
        intervals.append((start, half))
    return intervals


def eht_puncture_dbr(requirement: dict[str, Any], frequency: Decimal, punctured: Segments,
                     bandwidth: Decimal) -> Decimal:
    """EHT preamble puncturing (contract section 5, eht_puncture, with the user's engineering reading).

    Args:
        requirement: The eht_puncture requirement (base_points and the edge / non_edge_ge40 / non_edge_20 cases).
        frequency: Signed offset from the channel centre.
        punctured: Merged punctured segments (low, high) on the 20 MHz grid, relative to the centre.
        bandwidth: Channel bandwidth in MHz.

    Returns:
        min(P, interim) where a puncture mask P applies, else the interim level, in dBr.
    """
    half = bandwidth / 2
    base = interim_dbr(breakpoints(requirement["base_points"]), abs(frequency))
    occupied = occupied_segments(punctured, half)
    occupied_low, occupied_high = occupied[0][0], occupied[-1][1]
    cases = requirement["cases"]
    masks: list[Decimal] = []
    has_edge = any(low == -half or high == half for low, high in punctured)
    if has_edge and not occupied_low <= frequency <= occupied_high:
        distance = occupied_low - frequency if frequency < occupied_low else frequency - occupied_high
        masks.append(interim_dbr(breakpoints(cases["edge"]["points"], occupied_high - occupied_low), distance))
    for low, high in punctured:
        if low == -half or high == half or not low <= frequency <= high:
            continue
        if high - low >= 40:
            below = next(end - start for start, end in occupied if end == low)
            above = next(end - start for start, end in occupied if start == high)
            masks.append(interim_dbr(breakpoints(cases["non_edge_ge40"]["points"], below), frequency - low))
            masks.append(interim_dbr(breakpoints(cases["non_edge_ge40"]["points"], above), high - frequency))
        else:
            masks.append(interim_dbr(breakpoints(cases["non_edge_20"]["points"]), frequency - low))
    return min(max(masks), base) if masks else base


def _p80_rule(level_1: Decimal, level_2: Decimal, zero_rule: bool) -> str | None:
    """Return the 80+80 rule (steps 1-3) that applies to a pair of segment levels, or None (step 4).

    Step 3 is written "both not in [-20, 0]" for VHT and "both < -20" for HE; with levels never above 0 dBr the two
    conditions are the same.
    """
    if zero_rule and (level_1 == 0 or level_2 == 0):
        return "zero"
    if NEG40 < level_1 < NEG20 and NEG40 < level_2 < NEG20:
        return "sum"
    if level_1 < NEG20 and level_2 < NEG20:
        return "max"
    return None


def _p80_value(rule: str, level_1: Decimal, level_2: Decimal) -> Decimal:
    """Evaluate an 80+80 rule on a pair of segment levels (power sum in decimal arithmetic)."""
    if rule == "zero":
        return Decimal(0)
    if rule == "sum":
        return 10 * (Decimal(10) ** (level_1 / 10) + Decimal(10) ** (level_2 / 10)).log10()
    return max(level_1, level_2)


def _critical_frequencies(points: Points, centers: tuple[Decimal, Decimal]) -> list[Decimal]:
    """Return the breakpoints and -40 / -20 / 0 dBr crossings of both segment masks, as sorted frequencies."""
    offsets = {offset for offset, _ in points} | {Decimal(0)}
    for (low_offset, low_dbr), (high_offset, high_dbr) in zip(points, points[1:]):
        for level in (NEG40, NEG20, Decimal(0)):
            if low_dbr != high_dbr and min(low_dbr, high_dbr) <= level <= max(low_dbr, high_dbr):
                offsets.add(low_offset + (level - low_dbr) * (high_offset - low_offset) / (high_dbr - low_dbr))
    return sorted({center + sign * offset for center in centers for offset in offsets for sign in (1, -1)})


def _defined_end(frequency: Decimal, critical: list[Decimal], rule_at: Callable[[Decimal], str | None],
                 step: int) -> tuple[Decimal, str]:
    """Walk from an undefined frequency to the nearest region where a rule 1-3 holds.

    The rule outcome is constant on each open interval between consecutive critical frequencies, so each interval is
    tested at its midpoint and each critical frequency at itself.

    Args:
        frequency: The frequency where no rule holds.
        critical: Critical frequencies beyond it, nearest first.
        rule_at: Rule outcome at a frequency.
        step: -1 when walking down, +1 when walking up (tests the unbounded outer interval).

    Returns:
        The end point of the undefined region and the rule of the defined region next to it.

    Raises:
        ValueError: When no rule holds anywhere on that side.
    """
    position = frequency
    for point in critical:
        rule = rule_at((point + position) / 2)
        if rule is not None:
            return position, rule
        rule = rule_at(point)
        if rule is not None:
            return point, rule
        position = point
    rule = rule_at(position + step)
    if rule is None:
        raise ValueError("80+80 mask: no region where rules 1-3 hold on one side of the frequency")
    return position, rule


def p80_dbr(requirement: dict[str, Any], frequency: Decimal, centers: tuple[Decimal, Decimal]) -> Decimal:
    """80+80 mask (contract section 5): rules 1-3 in order; elsewhere dB interpolation between analytic end points.

    Args:
        requirement: The 80p80 requirement (one 80 MHz segment's points and zero_rule).
        frequency: Frequency in the frame of the segment centres.
        centers: The two segment centres.

    Returns:
        The interim level in dBr.

    Raises:
        ValueError: When the undefined region has no usable end points.
    """
    points = breakpoints(requirement["points"])
    zero_rule = requirement["zero_rule"] is True

    def levels(position: Decimal) -> tuple[Decimal, Decimal]:
        """Return the two segment masks (dBr) at a frequency."""
        return interim_dbr(points, abs(position - centers[0])), interim_dbr(points, abs(position - centers[1]))

    def rule_at(position: Decimal) -> str | None:
        """Return the rule 1-3 that holds at a frequency, or None."""
        return _p80_rule(*levels(position), zero_rule)

    rule = rule_at(frequency)
    if rule is not None:
        return _p80_value(rule, *levels(frequency))
    critical = _critical_frequencies(points, centers)
    left, left_rule = _defined_end(frequency, [point for point in reversed(critical) if point < frequency], rule_at, -1)
    right, right_rule = _defined_end(frequency, [point for point in critical if point > frequency], rule_at, 1)
    if left == right:
        raise ValueError("80+80 mask: rules 1-3 fail only at this single frequency, the interpolation is undefined")
    left_value = _p80_value(left_rule, *levels(left))
    right_value = _p80_value(right_rule, *levels(right))
    return left_value + (right_value - left_value) * (frequency - left) / (right - left)


def mask_limit(requirement: dict[str, Any], frequency: Decimal, reference: Decimal, context: dict[str, Any]) -> Decimal:
    """Return the mask limit in dBm/MHz at one frequency.

    Args:
        requirement: A mask requirement of any algorithm.
        frequency: Signed offset from the centre (plain / puncture) or a frequency in the centres' frame (80p80).
        reference: The 0 dBr reference in dBm/MHz.
        context: ``punctured`` and ``bandwidth`` (puncturing) or ``centers`` (80p80), validated by the caller.

    Returns:
        max(reference + mask level, absolute limit where it applies).

    Raises:
        ValueError: When the 80+80 interpolation is undefined at the frequency.
    """
    algorithm = requirement["algorithm"]
    offset = abs(frequency)
    if algorithm == "plain":
        dbr = interim_dbr(breakpoints(requirement["points"]), offset)
    elif algorithm == "he_puncture":
        dbr = he_puncture_dbr(requirement, frequency, context["punctured"], context["bandwidth"])
    elif algorithm == "eht_puncture":
        dbr = eht_puncture_dbr(requirement, frequency, context["punctured"], context["bandwidth"])
    else:
        centers = context["centers"]
        dbr = p80_dbr(requirement, frequency, centers)
        offset = min(abs(frequency - centers[0]), abs(frequency - centers[1]))
    absolute = requirement["absolute_limit"]
    start = to_dec(absolute["from_offset_mhz"])
    applies = offset >= start if absolute["from_inclusive"] else offset > start
    limit = reference + dbr
    return max(limit, to_dec(absolute["value"])) if applies else limit
