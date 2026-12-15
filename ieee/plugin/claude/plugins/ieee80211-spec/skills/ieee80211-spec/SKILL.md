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
     `get_clause` with spec "11be", clause "36.3.20.4.3" (which bandwidths and test conditions apply), then
     `get_table` with spec "11be", table "36-65" (column headings and notes). Only if either is not found,
     `search_spec` with query "transmitter constellation error", spec "11be". In the answer, say which PPDU column
     (MU, or TB with its EHT-MCS 7 power condition) the values come from and give the table's notes.
   Otherwise:
   - `search_spec` with 2-5 English keywords in the standard's terms; every word must occur. Translate Chinese or
     shorthand first: EVM -> "transmitter constellation error" / "relative constellation error", preamble puncturing
     -> "punctured", "11ax" -> HE (clause 27), "11be" -> EHT (802.11be-2024 clause 36), units as printed ("µs").
   - `get_toc` with a clause prefix and depth to browse, or go straight to a clause or table number you know.
3. Read the source: `get_clause` (follow the cursor while the answer says it is incomplete) and `get_table`
   (read its notes and any same-numbered parts it points to).
4. Answer with three parts kept apart: quoted text with its source, your calculations, your interpretation.
   Apply limits and boundaries exactly as written. If the standard gives no value, say so; do not fill it in.
   "No match" is not "not in the standard": try other words before concluding.

Figures and equations come out as text labels only: give the PDF page and say the point is unchecked.
