# 限值表覆蓋清單（2026-11-26，rev 5；配合 schema 0.2）

給實作匯出與核對的工程師。正式匯出（`release_status: "released"`）依這份清單逐項檢查：清單內每一項都要有記錄，且核對狀態是
`verified` 或 `not_applicable`（見 `LIMITS_JSON_SCHEMA_0_2.md` 第 1 節）。定案後轉成機器可讀的清單檔
（每列：`id`、條件、來源、核對 / 發布 / 判定能力狀態），由匯出程式讀取；這份文件說明範圍、ID 規則與理由。

依據版本（使用者 2026-11-25 裁決）：VHT / HE = IEEE Std 802.11-2024 第 21 / 27 章；EHT = IEEE Std 802.11be-2024 第 36 章。
範圍裁決（同日）：頻譜遮罩含 80+80、preamble puncturing、non-HT duplicate；TB PPDU 要求全收；EHT-MCS 8 EVM 缺列等勘誤再發布。
原文歧義的解讀（同日）：見契約第 10 節；下表的狀態已依裁定填寫。
rev 5（2026-11-26）：VHT non-HT duplicate EVM 依第 17 章建記錄（使用者：WLAN spec 工具要給通用回答，章節範圍與 schema 不是不答的理由）；`invalid_combinations` 每項標 `metrics`（schema 0.2）；機器可讀清單為 `limits/coverage.json`。

## 0. 計數與 ID 規則

- **資料記錄**：JSON 裡的一筆。**驗證配置**：Phase 3 用來確認載入端查得到正確記錄、算得出正確結果的查詢（例：EHT 打洞的三種 case、
  混合區段、左右 M 不同）。兩種數字分開統計，也分開統計「已核對」與「可自動判定」。
- 共用同一數值的不同配置拆成不同記錄（例：RX 160 與 80+80、VHT 與 non-HT duplicate 遮罩因 VBW 不同），數值與出處相同。
- **合法組合**：依標準的 MCS 表列出；不合法組合不建記錄，寫進資料集的 `invalid_combinations`（用 `applies_to` 結構，含 DCM 等條件），
  載入端據此回「組合不合法」；查詢缺少判斷合法性所需的欄位時回「缺條件」。
- **ID**：`<standard>.<metric>.<條件片段>`，條件片段固定順序 `band` → `bw` → `seg` → `ppdu` → `mcs` → `dcm` → `class` → `case`，例：
  `11ax.evm.su_mu.mcs9`、`11ax.evm.tb_above.mcs0_dcm`、`11be.mask.5g.bw320.punct`、`11ac.sens.bw80p80.mcs9`。
  ID 一經發布不改；記錄內容變更升 `dataset_version`。

## 1. EVM

| standard | 記錄（MCS × 欄位） | 筆數 | 狀態備註 |
|---|---|---:|---|
| 11ac | MCS 0–9（Table 21-24） | 10 | |
| 11ac | non-HT duplicate：每個 20 MHz 子通道依 17.3.9.7.4 Table 17-20，以 `non_ht_rate_mbps` 6–54 Mb/s 區分（Table 17-4） | 8 | |
| 11ax | MCS 0–11 無 DCM、MCS 0/1/3/4 有 DCM，× SU/ER SU/MU、TB above、TB at_or_below（Table 27-56） | 16 × 3 = 48 | MCS 10/11 為 `any_of` + compensation 條件；DCM 與上一級 MCS 同列共用限值 |
| 11be | MCS 0–13、14、15 × MU、TB above、TB at_or_below（Table 36-65） | 16 × 3 = 48 | MCS 8 三欄 `missing_source` / `source_row_missing`（等勘誤）；MCS 14 TB 兩欄 `not_applicable`（表中 N/A） |

## 2. 中心頻率與 symbol clock 容差

| standard | band | 記錄 | 筆數 |
|---|---|---|---:|
| 11ac | 5 GHz | center freq、symbol clock（±20 ppm） | 2 |
| 11ax | 2.4 / 5 / 6 GHz | center freq、symbol clock（2.4 GHz ±25、5 / 6 GHz ±20 ppm） | 6 |
| 11be | 2.4 / 5 / 6 GHz | 同上 | 6 |

## 3. 頻譜遮罩

| standard | 記錄 | 筆數 | 狀態備註 |
|---|---|---:|---|
| 11ac | 5 GHz `plain` 20 / 40 / 80 / 160（VHT，VBW 30 kHz） | 4 | |
| 11ac | 5 GHz `80p80`、`segment_peaks: equal`（`zero_rule` 依裁定） | 1 | `verified` + `interpretation` |
| 11ac | 5 GHz `80p80`、`segment_peaks: unequal` | 1 | `missing_source` / `source_ambiguous` |
| 11ac | non-HT duplicate 40 / 80 / 160 / 80+80（沿用 VHT 曲線，另立記錄） | 4 | |
| 11ax | 2.4 GHz `plain` 20 / 40（40 MHz 絕對限制只在頻偏 > 19.5：`from_offset_mhz: 19.5`、`from_inclusive: false`） | 2 | |
| 11ax | 5 GHz、6 GHz `plain` 20 / 40 / 80 / 160（VBW 7.5 kHz） | 8 | 兩頻段數值相同，分開記錄 |
| 11ax | 5 / 6 GHz `80p80`（HE 原文有 0 dBr 規則，不分 `segment_peaks`） | 2 | |
| 11ax | 5 / 6 GHz `he_puncture`（80 / 160） | 4 | `verified` + `interpretation`（0.5 MHz 只從 occupied 側邊界量，2026-11-25 裁定）；打洞允許的頻寬以原文為準，Phase 3 核對 |
| 11ax | non-HT duplicate 遮罩 | 1 | `missing_source` / `dependency_unavailable`（待查跨章引用） |
| 11be | 2.4 GHz `plain` 20 / 40（40 MHz 絕對限制任何頻偏） | 2 | |
| 11be | 5 GHz、6 GHz `plain` 20 / 40 / 80 / 160 / 320 | 10 | |
| 11be | 5 / 6 GHz `eht_puncture`（80 / 160 / 320），三種 case 與混合區段是驗證配置 | 6 | `verified` + `interpretation` |
| 11be | 5 / 6 GHz non-HT duplicate 320（318 / 161 / 320 / 480）、80 / 160（VHT 曲線），VBW 30 kHz | 6 | |
| 11be | 5 / 6 GHz non-HT duplicate `eht_puncture`（`points` 依 Fig 36-71..73，過渡 1 MHz） | 6 | `verified` + `interpretation` |

## 4. TB PPDU 追加要求（11ax / 11be，依 27.3.15 / 36.3.16）

| 項目 | metric | 每個 standard 的記錄 | 狀態備註 |
|---|---|---|---|
| 殘差 CFO | `tb_residual_cfo` | TB data 350 Hz、non-HT / dup 回應 2 kHz（2 筆） | 量測起點 HE / EHT 不同 |
| 發送起始時間 | `tb_start_time` | ±0.4 µs、基準 16 µs（1 筆） | 起算點在 signal extension 之前 |
| 絕對發射功率準確度 | `tb_abs_power_accuracy` | Class A ±3、Class B ±9 dB（2 筆） | `manual_required`、室溫（裁定） |
| RSSI 準確度 | `tb_rssi_accuracy` | Class A ±3、Class B ±5 dB（2 筆） | RSSI 與實際接收功率之差；室溫 |
| 相對發射功率準確度 | `tb_rel_power_accuracy` | Class A `not_applicable`、Class B ±3 dB（2 筆） | 室溫（裁定） |
| 最小發射功率 | `tb_min_tx_power` | `max_of`（1 筆） | 能力要求 |
| 低功率 EVM | `tb_low_power_evm` | 1 筆（填入 MCS 7 的 EVM） | |
| Unoccupied 子載波 EVM | `tb_unoccupied_evm` | 1 筆 `equation_ref` | `manual_required`（裁定） |
| 欄位功率差 | `tb_field_power_ratio` | HE 1 筆；EHT ≤ 242 tones `shall` 1 筆、> 242 tones `should` 1 筆 | |

**excluded**（不建記錄，寫明理由以便追溯「TB 全收」的每一項）：symbol clock 依 CFO 相同 ppm 補償（非數值要求）、
CCA-OCSED 門檻（引用 MIB 變數，非固定數值）、功率預校正公式（實作方法，非限值）、PE 支援長度與 aRxPHYStartDelay（能力 / 常數，非量測限值）。
AP 端在 27.3.15 / 36.3.16 沒有可量測限值。

## 5. RX 最小靈敏度

| standard | 記錄（MCS × 頻寬） | 筆數 | 狀態備註 |
|---|---|---:|---|
| 11ac | MCS 0–9 × 20 / 40 / 80 / 160 / 80+80（Table 21-25；160 與 80+80 數值相同，分開記錄） | 50 | 不合法 MCS / NSS / 頻寬組合進 `invalid_combinations` |
| 11ax | MCS 0–11 + DCM 0/1/3/4 × 20 / 40 / 80 / 160 / 80+80（Table 27-58） | 80 | |
| 11be | MCS 0–13、14、15 × 20 / 40 / 80 / 160 / 320（Table 36-67） | 80 | MCS 14 在 20 / 40 MHz `not_applicable`（表中 N/A）；MCS 8 有值 |

共同 `test_conditions`：PER < 10 %（嚴格小於）；PSDU 長度（VHT 4096；HE BPSK+DCM 2048、其他 4096；EHT MCS 14 / 15 2048、
其他 4096）；GI 與 BCC / LDPC 條件依各 PHY 條文；輸入位準以每個接收天線的平均功率計。

`applies_to` 結構：`ppdu_format` 依條文的測試 PPDU（VHT = `VHT`、HE = `HE_SU`、EHT = `EHT_MU`）；VHT / HE 的 20 / 40 / 80 / 160 MHz 記錄帶
`segments: contiguous`，80+80 記錄只帶 `segments: "80+80"`（不寫頻寬）；EHT 記錄帶 `puncturing: false`（條文限不打洞），讓 EHT-MCS 14 的
合法性規則與 20 / 40 MHz 的 N/A 記錄都能正確選到。VHT-MCS 表的 Not valid 規則限 `ppdu_format: VHT`（non-HT duplicate EVM 查詢沒有 VHT-MCS）。

## 6. MCS 對應與 `invalid_combinations`

- 11ac：MCS 0–9（Table 21-29 起）；Not valid：20 MHz MCS 9 在 NSS 1/2/4/5/7/8、80 MHz MCS 6 在 NSS 3/7 與 MCS 9 在 NSS 6、
  160 MHz MCS 9 在 NSS 3。
- 11ax：MCS 0–11（Table 27-62 起）；DCM 只在 MCS 0/1/3/4、NSS 1/2（27.3.12.9 通則，不必逐張 RU 表）；HE ER SU 只有
  <MCS 0–2, NSS 1>，106-tone RU 只有 <MCS 0, NSS 1>（27.3.7）。
- 11be：MCS 0–13、15（Table 36-71）；MCS 14 = EHT DUP（選配、6 GHz、80 / 160 / 320 MHz、不打洞、SU、LDPC、NSS 1；36.3.5）；
  MCS 15 只能 NSS 1、非 MU-MIMO（36.1.1）。
- 每項 `invalid_combinations` 只列判定會受影響的 metric（目前 MCS / NSS / DCM 類是 `evm` + `min_sensitivity`）；表格已標 N/A 的
  組合（EHT-MCS 14 的 TB EVM、20 / 40 MHz 靈敏度）維持 `not_applicable` 記錄，不另加會命中的項目：EHT-MCS 14 的 EVM 與靈敏度
  規則分開列，靈敏度規則只在 80 / 160 / 320 MHz。HE ER SU 只能用 106 / 242-tone RU（其他 RU 大小以三段 `ru_tones` 範圍排除）。SU / LDPC / MU-MIMO / STBC
  等無法用 `applies_to` 表達的前提寫在記錄 `summary`。

## 7. 未決

- HE non-HT duplicate 遮罩的跨章引用調查；HE 打洞允許的頻寬核對。
- HE ER SU 的頻寬限制隨遮罩批次決定（VHT MCS 表 Not valid 已隨 RX 批次加入 `invalid_combinations`）。
