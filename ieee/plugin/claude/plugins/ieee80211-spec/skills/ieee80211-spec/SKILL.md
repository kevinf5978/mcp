---
name: ieee80211-spec
description: Answer IEEE 802.11 (Wi-Fi) standard questions from the original text of IEEE Std 802.11-2024 and 802.11be-2024 - TX EVM / constellation error, spectral mask, RX sensitivity, MCS and rate tables, timing (SIFS, slot time), frame formats, operating classes (Annex E), amendments. Use whenever the user asks what the 802.11 standard requires or defines, including questions in Chinese or with shorthand such as "11ax 2.4G 40M mask".
---

# Answering from the IEEE 802.11 standard

Use the `ieee80211-spec` MCP tools; they return the standard's own text with the standard, clause or table number
and PDF page. The server's instructions carry the full answering rules; this is the working order.

1. Pick the standard: the version the user names, otherwise IEEE Std 802.11-2024 for HT / VHT / HE and
   802.11be-2024 (`spec` "11be") for EHT. Call `list_specs` only when the standard or version is unclear, or a
   tool answers that the standard is not found.
2. Find where the answer is. When the clause or table is known, read it directly (step 3) without searching:
   - EHT (11be) TX EVM / constellation error, any bandwidth (20 / 40 / 80 / 160 / 320 MHz):
     `get_clause` with spec "11be", clause "36.3.20.4.3" (which bandwidths and test conditions apply) and
     `get_table` with spec "11be", table "36-65" (column headings and notes). Only if either is not found,
     `search_spec` with query "transmitter constellation error", spec "11be". In the answer, say which PPDU column
     (MU, or TB with its EHT-MCS 7 power condition) the values come from and give the table's notes.
     Table 36-65 lists modulation and coding rate, not EHT-MCS numbers (only EHT-MCS 14 / 15 are named). When the
     question names EHT-MCS numbers or asks for all MCSs, also read the EHT-MCS table for the bandwidth's RU:
     `get_table` spec "11be", table "36-76" (20 MHz, 242-tone), "36-77" (40 MHz, 484-tone), "36-79" (80 MHz,
     996-tone), "36-82" (160 MHz, 2×996-tone) or "36-86" (320 MHz, 4×996-tone); plus "36-87" (EHT-MCS 14, EHT DUP
     mode) for 80 / 160 / 320 MHz. None of these reads depends on another: send the clause, Table 36-65 and these
     tables as parallel tool calls in one message, without a search first. Map each EHT-MCS to its Table 36-65 row by modulation and coding rate; an EHT-MCS with
     no matching row has no value in Table 36-65: say so and do not fill it in.
   - Transmit spectral mask, any PHY: follow "Spectral mask" below.
   Otherwise:
   - `search_spec` with 2-5 English keywords in the standard's terms; every word must occur. Translate Chinese or
     shorthand first: EVM -> "transmitter constellation error" / "relative constellation error", preamble puncturing
     -> "punctured", "11ax" -> HE (clause 27), "11be" -> EHT (802.11be-2024 clause 36), units as printed ("µs").
     A few known terms (EVM, SEM, CFO, RX sensitivity and their Chinese names) are also searched in the standard's
     wording; the answer lists them at the top. Other words, Chinese included, must occur as typed; give the
     standard with `spec`, not in the query.
   - `get_toc` with a clause prefix and depth to browse, or go straight to a clause or table number you know.
3. Read the source: `get_clause` (follow the cursor while the answer says it is incomplete) and `get_table`
   (read its notes and any same-numbered parts it points to).
4. Answer with three parts kept apart: quoted text with its source, your calculations, your interpretation.
   Apply limits and boundaries exactly as written. If the standard gives no value, say so; do not fill it in.
   "No match" is not "not in the standard": try other words before concluding. A "Loose candidates (not evidence)"
   section (after No match, or after the hits of a long query) gives leads only: they may ignore conditions of the
   question (PHY, bandwidth, MCS, ...). Read a candidate with `get_clause` / `get_table` and answer only from that
   text; never cite a search hit or candidate line.
5. Check before answering (search short with the core English words; answer once what you read is enough):
   - At least one clause or table that addresses the question was read with `get_clause` / `get_table`. If not,
     search once more with a short topic (2-3 words, the object and its property or action) and read the best fit;
     if still nothing fits, say the answer is unverified rather than that the standard has no rule.
   - General rule and exceptions: when the question asks what is allowed or required in general and the hits are a
     procedure, mode or special case, also read the general clause (often a candidate titled with the short topic)
     and give the general rule first, then each exception with its condition.

Figures and equations come out as text labels only: give the PDF page and say the point is unchecked. Spectral
masks are the exception below: their breakpoints are in the text, so redraw them from it.

## Spectral mask

The mask figures are examples "not drawn to scale" and the tools return only their labels; the clause sentences give
the levels and breakpoints. Redraw the mask from the text, with only what the text states:

1. Read the mask clause directly, `max_chars` 20000, following the cursor until complete; send the reads you need in
   parallel and search only if one is not found. 802.11-2024: "16.3.7.4" (DSSS / HR-DSSS, ERP-DSSS/CCK),
   "17.3.9.3" (OFDM, ERP-OFDM), "19.3.18.1" (HT), "21.3.17.1" (VHT, VHT 80+80, non-HT duplicate), "27.3.21.1" (HE,
   HE 80+80, HE preamble puncturing). 11be: "36.3.20.1.1" (EHT, 320 MHz non-HT duplicate), "36.3.20.1.2" (EHT
   preamble puncturing), "36.3.20.1.3" (non-HT duplicate with puncturing).
2. Take each value from the clause's sentences, never from figure labels: the lines above a "[Figure ...]" marker can
   belong to another figure printed on the same page. Do not infer a segment's shape, a missing breakpoint or a
   transition from which labels are present or missing. The 0 dBr bandwidth is the full width; its edge offset is
   half; a bandwidth "not exceeding" a value is an upper limit: say so.
3. Give a breakpoint table: offset from the centre (MHz), level (dBr), the interpolation rule, the absolute limit
   (dBm/MHz) of the band with the offsets where it applies as written ("at any frequency offset", "greater than
   19.5 MHz"), and the measurement bandwidths, citing the clause and PDF page. When the question compares masks,
   work out each compared value once and use the same number in the table, the drawing and the text; find where the
   lines cross, then give one comparison table with every range where they are equal or differ, up to the offset
   where they become equal again (a difference of 0.03 dB is still a difference). That table is the only place that
   lists the ranges: elsewhere name the main differences and refer to the table, never saying they differ "only"
   somewhere. Write a rounded value as approximate ("about 0.025 dB"), not as a bound it may exceed. Show every value
   you interpolate with its two breakpoints and the substitution; half-way between two breakpoints the level is
   their average.
4. When the client has a chart or drawing tool (for example show_widget with SVG), draw the interim mask from that
   table the way the standard draws its mask figures: PSD axis at the centre with each dBr level written beside it;
   the mask as one solid line, mirrored only when the configuration is symmetric, in the shape the clause states for
   that PHY: straight between breakpoints where it interpolates linearly in dB (VHT, HE, EHT; where the clause does
   not say how breakpoints are joined, as for HT, name the figure as the reference for the joining and label the
   drawn joining unverified), steps where it gives a level over each range (DSSS: 0, -30 and -50 dBr, no -40 dBr),
   and the last level running flat beyond the last breakpoint out to both edges of the drawing; dotted guides from
   each breakpoint to its level and down to the frequency axis; frequency labels only at the breakpoint offsets,
   axis named "Freq [MHz]". Keep the frequency axis roughly to scale, but widen a transition too narrow to see (such
   as 159.5 to 160.5 MHz) so its slope and labels show, keeping the scale linear inside the widened range. Use one
   frequency-to-x mapping for everything drawn: put a point on every line, reference lines included, at every
   breakpoint of every line, at each crossing and at each shading edge, and draw shading and labels through the same
   mapping. Keep every label inside the drawing and clear of the mask line and of other labels (write
   0 dBr just under the top line). Caption, inside the drawing and broken into lines that fit its width (SVG text
   does not wrap; at 11 px keep a line under about 90 Latin characters in 680 px, fewer with CJK text): "<format>
   <bandwidth> interim transmit spectral mask, redrawn from the text of <standard> <clause>; not IEEE Figure <id>
   (PDF page <n>); not to scale; absolute limit not applied". Draw before you write the answer, then write the whole
   answer as reply text after it: the drawing replaces none of the table, sources or notes. Without such a tool
   give the table only and say that no drawing was made here.
5. Skip the drawing when the question is about one offset or boundary, or asks for numbers only.
6. Overall mask: only when the user gives the signal's maximum power spectral density Pmax in dBm/MHz (not the total
   power): limit = max(Pmax + interim dBr, absolute limit) at the offsets where the absolute limit applies. Show this
   as a calculation, and draw it only as a second line labelled with Pmax, on the same coordinates as the interim
   line. Where the interim line crosses the absolute limit (absolute limit - Pmax in dBr) on a sloped segment, the
   overall line lies on the interim line down to that computed crossing and runs flat from that same point; where
   they never cross, or the mask is stepped, take the higher value range by range without inventing a crossing.
   The IEEE figure is an example for the condition its text states (such as the -40 dBr level lying above the
   absolute limit): compare the given Pmax with that condition instead of assuming which Pmax the figure uses.
7. Draw only what the text defines and say what is missing; do not fill it in:
   - EHT preamble puncturing: the subchannel edge masks are defined by figures (Figure 36-65, 36-67, 36-69 and
     36-71 to 36-73), which the tools give only as labels. Draw the mask without puncturing, state the text's
     rules for combining the masks in words with every condition they carry (not just "take the lower value"), and
     say that the puncturing mask shape is on the figure's PDF page and unchecked; do not say the standard leaves it
     undefined.
   - HE preamble puncturing: give the clause's restriction as written and draw it: the mask without puncturing,
     lowered to -20 dBr across each punctured subchannel from 0.5 MHz past its boundary with an occupied subchannel,
     with the punctured subchannels shaded; leave out a second curve for the mask without puncturing unless the user
     asks to compare the two (give its values in the table). Anything you add for a case the text does not spell out
     (the 0.5 MHz transition, a punctured subchannel at the PPDU edge) is your interpretation: draw it dashed, label
     it so, and explain it from the limits the text gives at its ends; never cite figure labels or ticks, present or
     missing, as evidence for it.
   - Puncturing without the punctured subchannels, or 80+80 without both segment centres: give the rules and ask for
     the missing configuration before drawing anything; do not assume one. Never draw 80+80 as a contiguous 160 MHz
     mask.
   - Shade a subchannel between its own edge frequencies (such as 20 and 40 MHz), not between mask breakpoints.
