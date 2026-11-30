---
name: ieee80211-spec
description: Answer IEEE 802.11 (Wi-Fi) standard questions from the original text of IEEE Std 802.11-2024 and 802.11be-2024 - TX EVM / constellation error, spectral mask, RX sensitivity, MCS and rate tables, timing (SIFS, slot time), frame formats, operating classes (Annex E), amendments. Use whenever the user asks what the 802.11 standard requires or defines, including questions in Chinese or with shorthand such as "11ax 2.4G 40M mask".
---

# Answering from the IEEE 802.11 standard

Use the `ieee80211-spec` MCP tools; they return the standard's own text with the standard, clause or table number
and PDF page. The server's instructions carry the full answering rules; this is the working order.

1. `list_specs` once, to see which standards are imported.
2. Find where the answer is:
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
