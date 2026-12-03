# IEEE 802.11 限值 JSON 契約：schema 0.2（2026-11-26，rev 8）

給實作本工具（建表與匯出）與 qcom-cmp180-mcp 載入端的工程師。rev 2 / 4 / 5 / 6 依 Codex 第 5 / 7 / 10 / 11 輪審查修訂；rev 7 加入使用者對 HE 打洞邊界的裁定（Codex 第 22 輪提出）。
rev 8 升 schema 0.2（使用者 2026-11-26 裁定，Codex 第 26 輪建議）：`invalid_combinations` 每項加必填 `metrics`，只對列出的 metric 比對
（0.1 的規則不分 metric，查頻率容差也會被要求 MCS / NSS）；`applies_to` 加 `non_ht_rate_mbps`（VHT non-HT duplicate EVM 依第 17 章，
使用者 2026-11-26：WLAN spec 工具要給通用回答，不因 schema 或第一版章節範圍不答）。
這份文件定義 schema 0.2 的欄位型別與判定語意（schema 0.1 由 Codex 第 12 輪確認定版）；之後改格式要升 `schema_version`。
實際數值與逐筆出處在 Phase 3 建表時填入，範例數值只示範結構。
範圍與筆數見 `COVERAGE_LIST.md`。

## 1. 原則

- 只放數值、單位、比較方式、條件、出處與自行撰寫的摘要；不放 IEEE 原文句子。
- 依據版本固定（使用者 2026-11-25 裁決）：VHT / HE = IEEE Std 802.11-2024，EHT = IEEE Std 802.11be-2024。新版或勘誤要納入時
  由使用者裁決，升 `dataset_version` 並重新核對；不自動換版。
- 每筆有兩個獨立狀態：
  - **核對狀態** `status`：
    - `verified`：來源、數值或公式、必要條件都已逐格核對，有核對紀錄。必填 `limit`、`evaluation`、`requirement_level`、`verification_id`。
    - `not_applicable`：有**明確條文**證明不適用（`source_refs` 中 role `not_applicable_basis`）與核對紀錄。禁止 `limit`；
      找不到條文不算，不得用來表示「尚未支援」或填滿覆蓋表。
    - `missing_source`：禁止 `limit`；必填 `reason`：`source_row_missing`（來源缺列）/ `dependency_unavailable`（相依依據未取得或
      未找到）/ `not_yet_verified`（尚未核對）/ `source_ambiguous`（原文歧義，且使用者沒有裁定解讀）。
  - **判定能力** `evaluation`（只在 `verified`）：`automatic`（載入端可依 `limit` 判 pass / fail / unknown）或 `manual_required`
    （載入端一律回「需人工判定」並附出處，不得判 pass）。
- 原文有歧義而使用者裁定了解讀時，記錄可以是 `verified`，但必須帶 `interpretation`；原文歧義不因此消失，`summary` 要寫明。
- 正式匯出（`release_status: "released"`）依覆蓋清單逐項檢查：清單內任何一項缺記錄或不是 `verified` / `not_applicable` 就失敗並
  列出缺項，不留下新成品。覆蓋統計分列「已核對」與「可自動判定」。schema 可以表達 `missing_source`；但依此規則，
  峰值不同的 VHT 80+80、HE 80+80 打洞、6 GHz HE / EHT STA 的 40 MHz non-HT duplicate 等 `missing_source` 未解決前，資料集不能正式發布（縮小範圍先發布要使用者裁決，不得自行略過）。EHT-MCS 8 EVM 已由使用者裁定採用廠商文件的值（見第 10 節），不再是缺口。

## 2. 檔案層

```json
{
  "schema_version": "0.2",
  "dataset_version": "2026-11-26.1",
  "release_status": "draft",
  "sources": [
    {"doc_id": "IEEE Std 802.11-2024", "file_sha256": "<sha256>", "pages": 5956, "corrigenda": []},
    {"doc_id": "IEEE Std 802.11be-2024", "file_sha256": "<sha256>", "pages": 1020, "corrigenda": []}
  ],
  "invalid_combinations": [],
  "records": []
}
```

- 客戶載入端拒絕 `release_status: "draft"`，也拒絕不在支援清單上的 `schema_version`（0.x 期間只收 `"0.2"`；0.1 不再支援，不做相容層）。
- 重新下載會改變 `file_sha256`（浮水印日期）；雜湊不同要確認內容差異後才沿用核對狀態。`corrigenda` 空陣列 = 確認未納入勘誤。
- `invalid_combinations`：標準 MCS 表標為不合法的組合，以及條文限制（例：EHT-MCS 14 / 15 只能 NSS 1、HE DCM 開啟時只能 NSS ≤ 2）。
  每項 = `{"id", "standard", "metrics", "applies_to", "source_refs"}`（欄位封閉）：
  - `metrics`：必填、非空、不重複的第 4 節 metric 名稱陣列；沒有萬用值，也沒有省略時的預設。
  - `applies_to` 用第 3.1 節同一套欄位與比對規則；一項只表達一種「全部命中才不合法」的組合（AND）。「頻寬、MCS、NSS 任一違反
    即不合法」要拆成多項，不得寫進同一項。
  - 例：`{"id": "11ax.invalid.dcm_nss", "standard": "11ax", "metrics": ["evm", "min_sensitivity"],
    "applies_to": {"dcm": true, "nss": [3, 4, 5, 6, 7, 8]}, "source_refs": [...]}`。

  載入端選記錄前先比對：只看 `standard` 相同、且查詢的 metric 在 `metrics` 內的項目（範圍外的項目既不回報不合法，也不貢獻缺少的
  欄位；查詢缺 metric 或 metric 未知時不比對任何項目，沿用查無記錄的處理）。在這些項目內：
  - 查詢的已知欄位完全命中某一項 → 「組合不合法」，不是「缺記錄」；完全命中優先於其他只差缺欄位的項目，與項目順序無關。
  - 否則，某一項只差查詢沒提供的欄位就可能命中（例：查詢沒給 NSS）→ 「缺條件」（合併所有缺少的欄位），不得因為無法命中而
    繼續選記錄判定通過。
  - 某個 metric 判定 pass 只表示該 metric 的限值成立，不代表整個發射 / 接收配置合法（未列入 `metrics` 的限制不檢查）。
  - 表格中標為 N/A 的組合（例：EHT-MCS 14 的 TB EVM、20 / 40 MHz 靈敏度）用 `not_applicable` 記錄表達，不再另加會命中同一組合的
    不合法項目（否則會先回「組合不合法」）。

## 3. 每筆記錄

| 欄位 | 型別 | 規則 |
|---|---|---|
| `id` | string | 穩定、唯一；規則見覆蓋清單第 0 節 |
| `standard` | enum | `11ac` / `11ax` / `11be`。本資料集不含 `11b` / `11a/g` / `11n`，不得回退成其他 standard |
| `metric` | enum | 第 4 節列舉 |
| `applies_to` | object | 只能用第 3.1 節的欄位 |
| `test_conditions` | object | 只能用第 3.2 節的欄位 |
| `limit` | object | 第 4 / 5 / 6 節；`verified` 必填，其他狀態禁止 |
| `status` / `reason` / `evaluation` | enum | 第 1 節 |
| `requirement_level` | enum | `shall`（不符 = fail）/ `should`（不符回「建議未符合」，不算 fail，也不算不適用）；`verified` 必填 |
| `interpretation` | object | 採用使用者裁定時必填：`rule`（自行撰寫）、`reason`、`decided_by`、`date` |
| `source_refs` | array | 每項：`role`（`limit` / `condition` / `exception` / `not_applicable_basis`）、`doc_id`、`clause`、`table` / `figure` / `equation`（擇一或省略）、`locator`、`pdf_pages`（1 起算）、`printed_pages` |
| `verification_id` | string | 對應核對紀錄（repo 外，不含原文）；`missing_source` 且 `not_yet_verified` 時可省略 |
| `summary` | string | 自行撰寫的一句說明，不得抄原文 |

### 3.1 `applies_to`（記錄的適用條件；查詢時由載入端提供對應的值）

| 欄位 | 型別 / 允許值 | 說明 |
|---|---|---|
| `band_ghz` | 陣列，元素 `2.4` / `5` / `6` | |
| `bandwidth_mhz` | 陣列，元素 `20` / `40` / `80` / `160` / `320` | 80+80 不寫成 160，用 `segments`。`spectral_mask` 記錄的是**採用的遮罩頻寬**（第 3 章「N MHz mask PPDU」），不一定等於 PPDU 頻寬：例如 40 MHz PPDU 可用 80 MHz 遮罩發送，HE MU 打洞模式 6 / 7 用 160 MHz 遮罩 |
| `segments` | `"contiguous"` / `"80+80"` | 省略 = 不以此區分 |
| `segment_peaks` | `"equal"` / `"unequal"` | 80+80 兩段的最大頻譜密度是否相同；查詢必須提供，未知 → 缺條件，不得預設相同 |
| `ppdu_format` | 陣列，元素 `VHT` / `NON_HT_DUP` / `HE_SU` / `HE_ER_SU` / `HE_MU` / `HE_TB` / `EHT_MU` / `EHT_TB` / `NON_HT_TB_RESPONSE` | |
| `mcs` | 整數陣列 | 建表端依標準 MCS 表核對調變 / 碼率 / DCM 後直接列出 |
| `non_ht_rate_mbps` | 陣列，元素 `6` / `9` / `12` / `18` / `24` / `36` / `48` / `54` | non-HT（第 17 章 20 MHz 通道間隔）資料速率；用於 non-HT duplicate 每個 20 MHz 子通道依第 17 章判定的記錄 |
| `dcm` | boolean | |
| `nss` | 整數陣列 | 只在原文限值依 NSS 不同時使用 |
| `tx_power_case` | `"above_mcs7_max"` / `"at_or_below_mcs7_max"` | TB EVM 的兩欄；載入端需要「MCS 7 最大功率」的量測證據 |
| `device_class` | `"A"` / `"B"` | TB 準確度 |
| `ru_tones` | 物件 `{"min": int, "max": int, "max_inclusive": bool}` | 例：EHT field power ratio 的 ≤ 242 tones |
| `puncturing` | boolean | 遮罩是否有打洞；打洞區段由查詢提供（第 5 節） |

比對規則：不同欄位為 AND、陣列內為 OR；欄位省略 = 該記錄不以此欄區分。共用同一數值的不同配置（例：RX 160 MHz 與 80+80）
**拆成兩筆記錄**，數值與出處相同，不在單筆內表達 OR。

### 3.2 `test_conditions`（記錄固定的測試前提；載入端用來檢查量測證據是否相符）

| 欄位 | 型別 / 允許值 |
|---|---|
| `per_threshold` | `{"value": 10, "unit": "%", "operator": "lt"}` |
| `psdu_octets` | 整數 |
| `coding` | `"BCC"` / `"LDPC"` |
| `gi_us` | 數值 |
| `stbc` | boolean |
| `rbw_khz` / `vbw_khz` | 數值 |
| `channel` | `"AWGN"` |
| `rx_level_dbm` | 數值（例：TB CFO 的 primary 20 MHz 收 –60 dBm） |
| `rx_level_range_dbm` | `{"min": 數值, "max": 數值}`（兩端包含） |
| `statistic` | `{"type": "ccdf", "percent": 10}` |
| `measure_from` | `"after_HE_SIG_A"` / `"after_U_SIG"` / `"after_L_STF"` |
| `temperature` | `"room"` |
| `measured_at` | `"antenna_connector"` / `"per_receive_antenna"` |
| `regulatory` | `"noncontiguous_80p80_allowed"` |
| `tx_power_window` | `{"min": "tb_min_tx_power_threshold", "max": "p_max_mcs7_dbm", "min_inclusive": true, "max_inclusive": false}`（只用於 `tb_low_power_evm`；`min` / `max` 只能是第 6 節列舉的量） |

未列出的欄位、型別不符或不在允許值內，建表端拒絕匯出，載入端拒絕整份檔案。

`tx_power_window` 的證據規則：量測時的發射功率 P 必須落在窗內（P = 下界算在內，P = 上界不算——上界處改依 EVM 表的
`at_or_below_mcs7_max` 欄判定）；P 在窗外或兩個界線任一缺量測 → 該 requirement unknown。

## 4. metric、`limit` 與判定語意

`metric` 列舉：`evm`、`center_freq_tolerance`、`symbol_clock_tolerance`、`spectral_mask`、`min_sensitivity`、
`tb_residual_cfo`、`tb_start_time`、`tb_abs_power_accuracy`、`tb_rssi_accuracy`、`tb_rel_power_accuracy`、`tb_min_tx_power`、
`tb_low_power_evm`、`tb_unoccupied_evm`、`tb_field_power_ratio`。

量測要求（requirement）是最小單位，各有記錄內唯一的 `id`。`kind`：

| kind | 結構 | 比較 |
|---|---|---|
| `max` | `value`、`unit` | 量測值 ≤ value |
| `abs_max` | `value`、`unit`、`reference` | \|量測值 – reference\| ≤ value；量測值與 value 同單位 |
| `max_of` | 第 6 節 | 第 6 節 |
| `mask` | 第 5 節 | 每個頻率的量測功率 ≤ 遮罩 |
| `equation_ref` | 第 6 節 | 一律 `manual_required` |

組合固定兩層：`{"kind": "any_of", "options": [{"all_of": [requirement, ...]}, ...]}`；不允許更深的巢狀、不允許空陣列。
單一 requirement 可直接當 `limit`。

- **`when`**：該 requirement 的量測證據必須符合的設定（目前只有 `amplitude_drift_compensation: true / false`），不是跳過條件。
- **證據**：每個 requirement 只能用條件（`when` 與 `test_conditions`）相符的量測；同一筆量測可以用於多個條件相符的
  requirement（例：compensation 關閉的那筆同時評估下例 r1 與 r3），不得拿條件不符的量測充數。
- **三值**：每個 requirement → `pass` / `fail` / `unknown`（設定未知、量測無效或缺證據 → unknown）。
  `all_of`：全部 pass → pass；任一 fail → fail；其餘 unknown。`any_of`：任一路徑 pass → pass；全部路徑 fail → fail；其餘 unknown。
  例：HE 1024-QAM 只有 compensation 關閉時的 –33 dB → r1 fail、r2 缺證據、r3 pass → 路徑 2 unknown → 整體 **unknown**。

```json
{"kind": "any_of", "options": [
  {"all_of": [{"id": "r1", "kind": "max", "value": -35, "unit": "dB", "when": {"amplitude_drift_compensation": false}}]},
  {"all_of": [{"id": "r2", "kind": "max", "value": -35, "unit": "dB", "when": {"amplitude_drift_compensation": true}},
              {"id": "r3", "kind": "max", "value": -32, "unit": "dB", "when": {"amplitude_drift_compensation": false}}]}
]}
```

- **中心頻率 / symbol clock 容差**（`kind: abs_max`，`unit: ppm`，`reference: 0`）：量測值是相對標稱值的有號 ppm 誤差
  =（量到的值 – 標稱值）/ 標稱值 × 10^6；標稱值分別是頻道中心頻率與該 PHY 的標稱 symbol clock。換算由載入端做，不得拿 Hz 直接比較。
- **RX `min_sensitivity`**（`kind: max`，value = 限值輸入功率 dBm）：證據是「在某輸入功率 P 下量到的 PER」。
  P ≤ value 且 PER 符合 `per_threshold` → pass；P = value 且 PER 不符 → fail；其他（P < value 且 PER 不符、P > value）→ unknown。
  正式判定應在限值功率量測。

## 5. 頻譜遮罩（`kind: mask`）

每個 mask requirement 有 `algorithm`：`plain` / `80p80` / `he_puncture` / `eht_puncture`。分段點一律是「頻偏（MHz）→ dBr」，
dBr 相對訊號的最大頻譜密度；分段點之間 dB 域線性內插；端點包含。原文沒有定義「最大頻譜密度」用多少 RBW 取得，也沒有定義
100 kHz 讀值換算成 dBm/MHz 的方法，這屬於量測端的做法，契約只記 `test_conditions` 的 RBW / VBW。

**`plain`**（一般連續遮罩）：

```json
{"id": "r1", "kind": "mask", "algorithm": "plain",
 "points": [{"offset_mhz": 9.75, "dbr": 0}, {"offset_mhz": 10.5, "dbr": -20},
            {"offset_mhz": 20, "dbr": -28}, {"offset_mhz": 30, "dbr": -40}],
 "absolute_limit": {"value": -39, "unit": "dBm/MHz", "from_offset_mhz": 0, "from_inclusive": true}}
```

頻偏 = |f – 頻道中心|，左右對稱；小於第一點為 0 dBr；大於最後一點維持最後的值（原文「and above」，無上限）。
遮罩 = max(interim 換成絕對值, absolute_limit)；absolute_limit 只在頻偏 ≥ `from_offset_mhz`（`from_inclusive: false` 時為 >）參與。
原文「any frequency offset」= `0` / `true`；HE 2.4 GHz 40 MHz 原文是「greater than 19.5 MHz」= `19.5` / `false`。

**`80p80`**：`points` 是單一 80 MHz segment 的分段點；兩個 segment 的中心頻率由查詢提供（間距可變）。對頻率 f，m1 / m2 = 兩個
segment 各自的 `plain` interim 值（dBr），依序：

1. 若 `zero_rule: true`：m1 = 0 或 m2 = 0 → 0 dBr。HE 原文有此規則；VHT 原文沒有，依使用者裁定只在 `segment_peaks: "equal"`
   的記錄採用（帶 `interpretation`）；VHT `segment_peaks: "unequal"` 的記錄為 `missing_source` / `source_ambiguous`。
2. m1、m2 都 > –40 且 < –20 → 10·log10(10^(m1/10) + 10^(m2/10))。
3. VHT：m1、m2 都不在 [–20, 0]；HE：m1、m2 都 < –20 → max(m1, m2)。
4. 其餘頻率（1–3 都不成立的區間）：在該區間兩端點之間 dB 域線性內插；端點值取相鄰區間依 1–3 算出的值。區間端點是 m1 或 m2 跨過
   –40 / –20 / 0 dBr 的頻率與分段點，依分段線性函數**解析求出**，不得用取樣網格近似。
5. 遮罩 = max(上述 interim 換成絕對值, absolute_limit)；`test_conditions.regulatory: noncontiguous_80p80_allowed`。

**`he_puncture`**：打洞區段由查詢提供（相對頻道中心的 `[low_mhz, high_mhz]` 陣列；相鄰區段合併成一段，原文的 N×20 MHz 打洞通道）。
對打洞區段內的頻率 f，d = f 到**所屬區段中與 occupied 子通道相鄰的邊界**的最近距離；PPDU 邊緣不算邊界（使用者 2026-11-25 裁定，
記錄帶 `interpretation`）：d ≥ 0.5 MHz → 遮罩 = min(interim, –20 dBr)；d < 0.5 MHz → 只套 interim（原文對這段沒有額外要求）。
打洞區段外（含 PPDU 外側）為 interim。最後與 absolute_limit 取大。範例圖的形狀不轉成資料（Fig 27-62 在 20..20.5 MHz 的斜線、
40..40.5 MHz 的 –20 dBr 延伸不採用）。

**`eht_puncture`**：打洞區段由查詢提供；每個區段依位置自動判定 case（`edge`：區段接到 PPDU 邊緣；`non_edge_ge40`：非邊緣且連續 ≥ 40 MHz；
`non_edge_20`：非邊緣單一 20 MHz），各 case 的分段點存在記錄中：

```json
{"id": "r1", "kind": "mask", "algorithm": "eht_puncture", "base_points": "<同頻寬 plain 的 points>",
 "cases": {
   "edge":          {"points": [[0, 0], [0.5, -20], ["M/2", -28]], "M": "occupied_span"},
   "non_edge_ge40": {"points": [[0, 0], [0.5, -20], ["M/2", -25]], "M": "adjacent_contiguous_occupied"},
   "non_edge_20":   {"points": [[0, 0], [0.5, -20], [10, -23], [19.5, -20], [20, 0]]}},
 "absolute_limit": {"value": -39, "unit": "dBm/MHz", "from_offset_mhz": 0, "from_inclusive": true}}
```

`points` 是各 case 數值的唯一來源（`[頻偏 MHz, dBr]`，頻偏可為 `"M/2"`）。non-HT duplicate 的 EHT 打洞另立記錄，其 `points`
依原文 Fig 36-71 / 36-72 / 36-73 填入（0 → –20 dBr 的過渡寬度是 1 MHz），不由載入端改寫 0.5 MHz 的點。

依使用者裁定的工程解讀（記錄帶 `interpretation`）：

1. 每個打洞區段各自套自己的 case，P 只在該 case 的**作用範圍**內有值；分段點之間 dB 域線性內插；最後一點之後持平到作用範圍邊界。
   - `edge`：作用範圍是 occupied 跨距之外（低於最低 occupied 下緣、高於最高 occupied 上緣，含 PPDU 外側）；頻偏從該 occupied
     邊緣往外量；M = 最低 occupied 下緣到最高 occupied 上緣的跨距；兩側都套。
   - `non_edge_ge40`：作用範圍是該打洞區段 `[low, high]`；從兩緣往內各算一條，頻偏從該緣往區段內量；M = 與該緣相鄰的連續
     occupied 頻寬（兩緣可不同）。
   - `non_edge_20`：作用範圍是該 20 MHz 打洞區段；頻偏從區段下緣往上量。
2. 同一頻率有多條打洞遮罩（`non_edge_ge40` 的兩緣）時，P = 其中的最大值。不同區段的作用範圍不重疊（edge 在 occupied 跨距外、
   non-edge 在各自區段內）。
3. 有 P 的頻率：遮罩 = min(P, interim)；沒有 P 的頻率：遮罩 = interim。
4. 最後與 absolute_limit 取大（打洞時仍適用）。

## 6. 特殊 kind

**`max_of`**（TB 最小發射功率，能力要求：設備必須能在不高於門檻的功率發射）：

```json
{"id": "r1", "kind": "max_of", "unit": "dBm",
 "terms": [{"input": "p_max_mcs0_dbm", "offset_db": -32}, {"value_dbm": -10}],
 "compare": {"measured": "min_achievable_tx_power_per_chain_dbm", "operator": "le"}}
```

門檻 = max(各 term)；`offset_db` 是 dB 差值。缺 `input` 或缺被比較的量 → unknown；不得拿每次實際發射功率比較。恰等於門檻 → pass。

列舉的輸入量（`max_of.input` 與 `tx_power_window` 只能用這些）：
- `p_max_mcs0_dbm`：該 chain 用 MCS 0 同時符合 EVM 與遮罩時能發的最大功率（天線接頭）。
- `p_max_mcs7_dbm`：該 chain 用 MCS 7 的最大發射功率（TB EVM 兩欄的分界；原文以 UL Target Receive Power = 127 量得）。
- `tb_min_tx_power_threshold`：同 standard `tb_min_tx_power` 記錄算出的門檻。

**`equation_ref`**（公式型限值；`evaluation` 固定 `manual_required`）：

```json
{"id": "r1", "kind": "equation_ref", "equations": ["27-141", "27-143", "27-144", "27-145"],
 "parameters": {"floor_db": -35, "r_by_ru_tones": {"26": 1, "52": 2, "106": 4, "242": 9, "484": 18, "996": 37}}}
```

`floor_db` 是門檻曲線的下限，不能脫離公式當成獨立的 EVM 比較門檻。原文中的參數歧義（例：ε 取 TB EVM 表哪一欄、EHT Eq 36-107
印出的範圍條件）寫在 `summary`，由人工判定者依量測情況決定。

## 7. TB metric 的被測量與參考量（11ax 27.3.15.3 / 11be 36.3.16.3）

| metric | limit | 被測量 / 參考量 |
|---|---|---|
| `tb_residual_cfo` | `abs_max` 350 Hz（TB data）/ 2 kHz（non-HT / dup 回應），`reference: 0` | 補償後的殘差 CFO；`test_conditions`：AWGN、`rx_level_dbm: -60`、`statistic` CCDF 10 %、`measure_from` |
| `tb_start_time` | `abs_max` 0.4 µs，`reference: 16` µs | 發送起始時間相對於觸發 PPDU 最後一個 OFDM symbol（有 PE 時為 PE）的結束時刻；此時刻在 signal extension 之前（原文 NOTE：等同含 signal extension 的結束後 SIFS 內 0.4 µs）；`measured_at: antenna_connector` |
| `tb_abs_power_accuracy` | `abs_max` Class A 3 / Class B 9 dB | 實際發射功率與「specified transmit power」之差；後者定義不清 → `evaluation: manual_required`、`temperature: room`（使用者裁定） |
| `tb_rssi_accuracy` | `abs_max` Class A 3 / Class B 5 dB | 回報的 RSSI 與實際接收功率之差；`rx_level_range_dbm` 2.4 GHz –82~–20、5 / 6 GHz –82~–30；`temperature: room` |
| `tb_rel_power_accuracy` | Class A `not_applicable`、Class B `abs_max` 3 dB | 連續 TB PPDU 間發射功率變化的達成誤差；`temperature: room`（使用者裁定） |
| `tb_min_tx_power` | `max_of`（第 6 節） | |
| `tb_low_power_evm` | `max`（直接填核對後的 MCS 7 EVM 值） | `source_refs` 同時引用 EVM 表 MCS 7 列（role `limit`）與 TB 條文（role `condition`）；`test_conditions.tx_power_window`（第 3.2 節）；HE `applies_to.mcs` = 0–7；EHT 原文用詞是 support，`requirement_level` 依原文定 |
| `tb_unoccupied_evm` | `equation_ref` | HE 限 RU < 2×996；EHT 限 RU / MRU < 4×996（`floor_db` –38） |
| `tb_field_power_ratio` | `max` 3 dB | HE；EHT 在 RU / MRU ≤ 242 tones 為 `shall`，> 242 tones 依原文用語另建 `should` 記錄 |

symbol clock 誤差「依 CFO 相同 ppm 補償」是非數值要求，列在覆蓋清單的 `excluded`（附理由）以便追溯。

## 8. 載入端（qcom-cmp180-mcp）規則

- 只讀 JSON；不需要 PDF、索引或本工具程式。拒絕 `draft`、不支援的 `schema_version`、未知的 `kind` / `algorithm` / 欄位 / 列舉值 / 單位、
  重複 `id`，以及違反第 1 節狀態必填 / 禁止規則的記錄（整份拒絕，不忽略）。
- 查詢條件先驗值：`conditions` 只能用第 3.1 節的欄位名（陣列欄位查詢時給單一值），值必須在該欄位允許值內（數值以值比較，5.0 = 5）；
  `ru_tones` 必須是該 standard 定義的 RU / MRU 大小（11ax：26 / 52 / 106 / 242 / 484 / 996 / 1992，27.3.2.2；11be 另加 MRU
  78 / 132 / 726 / 1480 / 1722 / 2476 / 2988 / 3472 與 4×996 = 3984，36.3.2.1–36.3.2.2.3；11ac 沒有 RU）。不符 → 「缺條件」並指出
  無效的欄位，不比對任何不合法組合或記錄（否則開放區間外的值會繞過不合法組合）。
- `spectral_mask` 查詢的 `bandwidth_mhz` 給實際採用的遮罩頻寬（依各 PHY 決定遮罩頻寬的條文與第 3 章定義），不得直接代入 PPDU 頻寬；不確定時回「缺條件」由使用者確認。
- 查詢：先比對 `invalid_combinations`（只看 `metrics` 含查詢 metric 的項目，規則見第 2 節；命中 → 組合不合法）；再依第 3.1 節找記錄。查詢缺少候選記錄要求的欄位 → 「缺條件」，不得跳過
  該候選而選到較寬鬆的記錄；零筆 → 「缺記錄」；多筆 → 錯誤（資料集問題）。
- 判定依第 4–7 節；`missing_source` / `not_applicable` / `manual_required` / `unknown` / `should` 未符合，原樣回報，不當成通過。
- 本案提供驗證樣本（Phase 3）：狀態組合與非法組合、HE 1024-QAM 證據重用、`max_of` 兩分支 / 恰等於 / 缺輸入 / 錯用發射功率、
  80+80 的 –40 / –20 / 0 邊界、EHT 三種 case 與混合區段 / 左右 M 不同 / 1 MHz 過渡、160 與 80+80 / 合法與不合法 NSS / 同曲線不同 VBW
  的查詢映射、TB 時間有無 signal extension、RX 恰在限值與低於限值但 PER 不符、發布反例（缺整筆、EHT-MCS 8 未解決、缺 interpretation）。
  對方的載入實作與「CMP180 內建限值是否一致」屬 qcom 專案。

## 9. 範例

```json
{"id": "11ax.evm.su_mu.mcs9", "standard": "11ax", "metric": "evm",
 "applies_to": {"ppdu_format": ["HE_SU", "HE_ER_SU", "HE_MU"], "mcs": [9], "dcm": false},
 "limit": {"id": "r1", "kind": "max", "value": -32, "unit": "dB"},
 "status": "verified", "evaluation": "automatic", "requirement_level": "shall",
 "source_refs": [{"role": "limit", "doc_id": "IEEE Std 802.11-2024", "clause": "27.3.21.4.3", "table": "27-56",
                  "locator": "row 256-QAM 5/6, col SU/ER SU/MU", "pdf_pages": [4326], "printed_pages": [4325]}],
 "verification_id": "v-0001",
 "summary": "HE SU / ER SU / MU PPDU，HE-MCS 9（256-QAM 5/6）的 EVM 上限。"}
```

```json
{"id": "11be.evm.mu.mcs8", "standard": "11be", "metric": "evm",
 "applies_to": {"ppdu_format": ["EHT_MU"], "mcs": [8]},
 "status": "missing_source", "reason": "source_row_missing",
 "source_refs": [{"role": "limit", "doc_id": "IEEE Std 802.11be-2024", "clause": "36.3.20.4.3", "table": "36-65",
                  "locator": "between rows 64-QAM 5/6 and 256-QAM 5/6", "pdf_pages": [865, 866], "printed_pages": [864, 865]}],
 "verification_id": "v-0002",
 "summary": "Table 36-65 沒有 256-QAM 3/4 這一列；不得用 HE 的值補。等勘誤。"}
```

（MCS 編號與調變 / 碼率的對應在 Phase 3 依 MCS 表核對；上例只示範結構。）

## 10. 原文歧義與使用者裁定（2026-11-25）

| 歧義 | 處理 |
|---|---|
| VHT 80+80 缺「任一段 0 dBr 取 0」規則，與 Fig 21-33 矛盾；兩段峰值不同時程序未定義 | 峰值相同：採用 HE 規則（`interpretation`）；峰值不同：`missing_source` / `source_ambiguous` |
| Unoccupied EVM 的 ε 欄位、HE 1024-QAM –35 / –32 在公式中取哪個；EHT Eq 36-107 範圍條件 | 收錄為 `equation_ref`、`manual_required`，歧義寫在 `summary` |
| 「nominal (room) temperature」的適用範圍；「specified transmit power」指哪個量 | 只在室溫判定（縮小適用範圍，不宣稱原文只限室溫）；絕對功率準確度 `manual_required` |
| EHT puncturing 的內插域、是否仍與絕對限制取大、混合打洞的組合 | 依第 5 節 `eht_puncture` 的工程解讀（`interpretation`） |
| HE puncturing 打洞區段接到 PPDU 邊緣時「距邊界 0.5 MHz」的邊界（Fig 27-62 與文字不一致） | 只從與 occupied 子通道相鄰的邊界量（第 5 節 `he_puncture`，`interpretation`） |
| EHT-MCS 8 EVM 缺列（Table 36-65 沒有 256-QAM 3/4；2026-12-03 使用者裁定） | `verified` + `interpretation`：MU 欄 -30 dB 取自 Anritsu MT8862A 說明文件（11be D7.0 Table 1）與 LitePoint 說明文件（兩份都列為 `limit` 出處，`sources` 另列這兩份文件）；兩份文件都沒有 TB 欄，TB 兩欄沿用 MU 值與 802.11-2024 Table 27-56 的 HE-MCS 8 TB 值（-30 / -30）；已發行標準沒有此列，勘誤補上後要重新核對 |
| HE 80+80 打洞（Bandwidth 6 / 7）只給遮罩頻寬 160 MHz，沒定義放在不相鄰兩段上的方式（2026-11-26） | `missing_source` / `source_ambiguous` |
| HE STA 的 40 MHz non-HT duplicate 依第 3 章定義套第 19 章：40 MHz 段落沒重述量測頻寬與內插；第 19 章沒有 6 GHz（2026-11-26） | 2.4 / 5 GHz：VBW 30 kHz、dB 直線連接（`interpretation`）；6 GHz：`missing_source` / `dependency_unavailable` |
| non-HT duplicate 80+80 與 VHT 80+80 同段原文（2026-11-26） | 沿用 VHT 80+80 裁定，依 `segment_peaks` 拆兩筆 |
| 標準沒有的配置（VHT 非 5 GHz、HE / EHT 2.4 GHz > 40 MHz、EHT 320 非 6 GHz、HE ER SU 非 20 MHz、HE 打洞非 HE MU 80 / 160、EHT MU 打洞 20 / 40）（2026-11-26；EHT STA 的 40 MHz non-HT duplicate 比照 HE STA 收錄） | 列 `invalid_combinations`，`metrics` 只有 `spectral_mask`，每項附出處 |

## 11. 其他未決

- `invalid_combinations` 的完整清單（HE DCM 的 MCS / NSS 限制以 27.3.12.9 的通則為準，不必逐張 RU 表核對）。
- 無法用 `applies_to` 表達的合法性前提（DCM 不可配 MU-MIMO / STBC、EHT DUP 只限 SU 且用 LDPC、EHT-MCS 15 不可 MU-MIMO）寫在相關記錄的
  `summary`，載入端不自動檢查。
- amplitude drift compensation 與 CMP180 設定的對應（TechAssist 查到 `...:COMPensation:TRACking:LEVel`，待查證；屬 qcom 專案）。
