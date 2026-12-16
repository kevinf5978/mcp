# 檢索固定題組（2026-11-27）

給維護檢索工具的工程師。題組檔 `tests/golden/retrieval_set.json`，由 `tests/test_golden_retrieval.py` 對你自己的索引檢查。
改了 PDF 讀取、索引或搜尋程式後跑這組題，確認既有題目的條文、表格、頁碼、數值與關鍵條件沒有變；題組也記錄目前搜尋做不到的事。

限值數值的判定（選記錄、三值結果、遮罩計算）不在這裡，由 `limits/samples/evaluation_samples.json` 與 `tests/test_evaluate.py` 驗收（對照見第 4 節）。

## 1. 執行

```powershell
$env:IEEE80211_SPEC_DATA = "C:\path\to\ieee80211-spec-data"
.venv\Scripts\python.exe -m pytest tests/test_golden_retrieval.py -q
```

- **改了 `pdf_layout.py`、`document.py` 或 `store.py` 的匯入部分，先用目前的程式重新匯入，再跑題組**，並把索引版本
  （`list-specs` 的匯入時間）記在開發紀錄。題組只比對 PDF 的 SHA-256，不知道索引是哪一版程式建的；拿舊索引跑會全過，卻沒驗到新程式。
- 不需要索引的檢查一律執行：題組檔格式（`test_golden_file_format`）與格式反例（`test_golden_file_format_rejects`）。
- 其餘題目只在 `IEEE80211_SPEC_DATA` 的索引含有題組 `documents` 列出的文件、且 SHA-256 相同時執行，否則略過
  （`-rs` 會顯示原因）。換了 PDF 版本，頁碼與表號都可能不同，題組要重新建立。
- 索引是舊 schema 時會直接報錯，先重新匯入。

## 2. 欄位

檔案層只能有 `format`、`about`、`documents`（至少一份文件，值是 64 位小寫十六進位 SHA-256）與 `questions`。
所有物件的欄位都是封閉的，型別也會檢查：打錯字或少寫會讓格式檢查失敗，不會靜默略過。

### 每題

| 欄位 | 內容 |
|---|---|
| `id` | 題號 G01… |
| `seed` | 來源：第 29 輪出題（Codex）、3.5b 修正案例、README 已知限制、FTS5 切詞 |
| `covers` | 涵蓋類別的標籤（`en_dash`、`cross_page`、`appendix`、`known_limitation`、`duplicate_number`、`chinese`、`fts_tokenization`、`unit`、`table_note`、`revision_marks`、`not_applicable`、`missing_row`、`comparison_direction`、`boundary` 等）。只是標籤，實際驗到什麼看第 4 節 |
| `question` | 使用者的中文提問（自寫，不是原文） |
| `cli_zh` | 使用者直接把中文打進 CLI 的查詢與結果（選填） |
| `agent_en` | agent 轉成英文關鍵字的搜尋 |
| `lookups` | get_clause / get_table / toc 的檢查 |

`cli_zh` 與 `agent_en` 分開記錄：前者量 CLI 單獨面對中文提問的能力，後者量英文關鍵字的檢索結果。
`cli_zh` 全部 no_match 有回歸價值，但不能算成「中文能力通過」。題組也沒有測 agent 能不能自己想出這些關鍵字。

### 搜尋（`cli_zh`、`agent_en` 的每一筆）

| 欄位 | 內容 |
|---|---|
| `origin` | 只用於 `agent_en`，必填：`round29` = 第 29 輪作答時實際送出的查詢（依當時順序，含沒找到的）；`added` = 建題組時補的查詢（多半改用標準用詞） |
| `spec` | 文件（`802.11-2024`、`802.11be` 等唯一片段） |
| `query` | 查詢字 |
| `expect` | `"no_match"`，或必須出現在前 5 筆的清單（`"clause 27.3.21.1"`、`"table 36-65"`）；空清單必須搭配 `absent`（只記漏找） |
| `absent` | 目前**不在**前 5 筆的目標（已知漏找的現況快照）。搜尋改善後這項會失敗，提醒重新核對並更新題組；它不證明全文沒有命中 |
| `note` | 為什麼這樣記錄（自寫說明，不受長度限制，靠人工審查） |

### 查閱（`lookups` 的每一筆）

| 種類 | 可用的檢查 |
|---|---|
| `get_clause` | `pdf_pages`、`printed_pages`、`level`、`other_occurrences`（原文重號的另一條）、`body_contains`、`body_excerpt`（見下） |
| `get_table` | `pdf_pages`、`printed_pages`、`other_occurrences`、`row_count`、`notes_count`（表下 NOTE 與字母腳註的行數）、`rows_include` / `rows_exclude`（某列的開頭幾格完全相同）、`cells_contain`（某格含此片段，例如表內 NOTE 列）、`notes_contain`（表下 NOTE / 字母腳註含此片段） |
| `toc` | `toc` 前綴（`""` = 從最上層）、`depth`、`include` / `exclude`、`first` + `first_pdf_page`（必須成對） |

每筆至少要有一項檢查；清單型檢查不得是空清單，文字項目不得只有空白（`other_occurrences: []` 例外，表示沒有同號的另一條；`rows_include` 的儲存格可以是 "" 表示空白格），數字欄位不接受 true / false。
`body_contains`、`cells_contain`、`notes_contain` 比對前會把換行壓成單一空白。這三種內容檢查與 `body_excerpt` 各有反例測試
（`test_content_check_detects_loss`）：把它檢查的正文、儲存格或 NOTE 清空（列數不變）後必須失敗。

**`body_excerpt`**（`{"from": 起點片段, "length": 字元數, "sha256": …}`）用於短片段綁不住的條件：例如 G11 的兩條路徑要同時綁定
門檻、比較方向與補償開關。正文壓空白後，從 `from` 第一次出現處取 `length` 個字元算 SHA-256 比對。repo 只放起點片段、長度與雜湊；
摘錄全文放 repo 外 `<data 資料夾>/verification/golden/<題號>-<序號>.txt`，建立或更新時要回原頁核對。失敗訊息只印新雜湊、不印原文。
反例測試 `test_excerpt_check_detects_changed_meaning`：對調 enabled / disabled、less than 改 greater than、–35 dB 改 –36 dB 都必須失敗。

## 3. 規則

- **不得放 IEEE 原文**：期望值只放條號、表號、頁碼、數值、單位、短標籤（調變、欄位值）、關鍵條件的短片段（例：比較方向「less than 10%」、
  適用範圍「greater than 19.5 MHz in the 2.4 GHz」）與工具自己的標記（`[+…+]`、`[-…-]`、`[Figure … on PDF page …`）。
  格式檢查會擋掉超過 40 字元的期望字串；這只是長度護欄，擋不住拆段拼接，新增題目仍要人工審查內容。
- 負號照原文的 en dash（U+2013）寫；單位照原文字元（PDF 同時用 U+00B5 µ 與 U+03BC μ，例：Table 16-4 是 μ）。
- 期望值要從原頁核對過，不能只抄工具輸出；新增題目時在 `note` 寫明特殊處理。
- **已知缺陷快照**：`note` 寫「Known defect snapshot」的期望值記的是目前的錯誤輸出，不是正確數值。這些題通過只代表行為沒變，
  不代表數值或條件正確；修好後要改成正確值（3.7 已把 G04 的「212 – 1 octets」、G05 的「16a」改成正確的 `^(...)` 標記，目前沒有快照題）。
- 搜尋題的 `round29` 查詢照實記錄、不改字；`added` 查詢要寫 agent 合理會送的字，不要為了通過而挑字。
- 驗收：`agent_en` 的正向 `expect` 全部通過（正確條文在前 5 筆）；數值、單位、頁碼錯誤零容忍。

## 4. 驗收條件 3 的對照

| 類別 | 檢索題組（本檔） | 限值判定（evaluation_samples.json / test_evaluate.py） |
|---|---|---|
| 邊界值 | 條件片段：G12「greater than 19.5 MHz」、G14「starting 0.5 MHz from the boundary」 | `he_evm_mcs9_boundary`、`vht_mask_40mhz_absolute_*`、`he_sta_dup40_5g_absolute_*`、`eht_*_punct_edge_*`、`he_tb_start_time_16_4_pass` |
| 正負號（en dash） | G01 / G03 / G05 / G08 / G09 / G10 / G15 / G16 的儲存格（`–5` 等） | 限值記錄直接存負數，正負號由核對紀錄回原頁驗 |
| 比較方向 | G11（兩條路徑的摘錄雜湊：≤、–35 / –32、補償開關）、G16「PER shall be less than 10%」 | `he_sens_per_exactly_10_fails`、`he_evm_mcs11_*` |
| 單位 | G04（µs / μs、us 不中）、G17（ppm、Hz、kHz、dBm、µs） | 記錄的 `unit` 欄位由 `limits-check` 驗 |
| 會改變數值或適用性的註腳 | G05 E-1 NOTE 列、G09 36-65 NOTE（MCS 7 最大功率、N/A）、G10 27-56 NOTE、G18 21-29 NOTE、G22 10-10 表下 NOTE | `eht_mcs14_tb_not_applicable`、`eht_sens_mcs14_bw20_not_applicable` |
| 缺條件 | — | `missing_dcm_condition`、`eht_mcs14_needs_conditions` |
| 多筆候選 | G19（9.4.2 兩份文件）、G24（原文重號） | `test_evaluate.py` 的 ambiguous 情境 |
| 不支援組合 | G18（Not valid）、G09（N/A） | `he_er_su_*_invalid`、`eht_mcs14_5ghz_invalid`、`eht_mask_320_in_5g_invalid` 等 7 筆 |
| 未核對資料 / 缺來源 | G15（Table 36-65 沒有 MCS 8 列） | `eht_mcs8_missing_source`、`he_sta_dup40_6g_missing_source`、`he_mask_80p80_punct_ambiguous` |
| 中文提問與 FTS5 切詞 | `cli_zh` 21 筆；G13（80+80）、G17（Pre-correction / Precorrection）、G28（1024-QAM、EVM） | — |

## 5. 目前結果（2026-11-27，第十三次匯入的索引）

28 題：`cli_zh` 21 筆、`agent_en` 58 筆、查閱 53 筆，全部符合記錄；內容檢查 26 項的清空反例、G11 摘錄的 3 種改義反例、
格式反例 18 項都會失敗。G11 摘錄已回 PDF p4327 原頁核對。
新增題目的表格期望值都回原頁圖片核對過（17-4、17-20、19-22、19-28、17-24、16-4、18-5、E-1、21-29、21-31、be 10-10）；
條款頁碼與其餘表格由 Codex 第 38 輪回原頁抽查，或已在限值記錄與第 29 / 37 輪核對過。

- `agent_en` 58 筆：
  - 正向命中 42 筆（`round29` 11、`added` 31）；
  - 記錄 no_match 5 筆；
  - 只記漏找（空 `expect` + `absent`）11 筆（`round29` 10、`added` 1）。

  「全部符合記錄」不等於 58 筆都找到了。
- `cli_zh` 21 / 21 沒有結果：查詢都含中文詞，而搜尋要求每個詞都出現。
- 漏找都是用詞問題，不是排序問題：
  - 標準寫 transmitter constellation error，不寫 EVM / HT / ERP（G01、G03、G28）；
  - 寫 punctured，不寫 preamble puncturing（G14）；
  - 802.11-2024 寫 Precorrection、11be 寫 Pre-correction（G17）；
  - 單位要打 µs / μs，不能打 us（G04）。

  `round29` 的 10 筆漏找當時都靠 toc 或 get-clause 補到。
- 建題組時新發現兩個限制（Codex 第 38 輪評為 Major），已在 3.7 修正（使用者 2026-11-27 裁定 Phase 4 前先修）：
  - 上標原本被攤平（Table 16-4 的 2¹² – 1 抽成「212 – 1」、E-1 的「16ᵃ」變「16a」）→ 現在是「2^(12) – 1 octets」「16^(a)」（G04、G05）。
  - 表下以字母編號的腳註原本只留在條款正文 → 現在也是表格的 notes。2024 有 14 張表（含 9-192、17-19、D-1、D-2、E-1–E-3、M-1），
    11be 0 張（第 42 輪子代理審查以全頁掃描確認；17-19 的腳註字母與內文之間沒有空格）。
- 用 3.5b 修正前的程式與索引跑同一組題，G05（E-1）、G21（clause 1）、G22（Table 10-10）、G23（E-4）、G24（重號）、G25（4.3.16a）都會失敗，
  題組能抓到這些回歸。

## 6. 術語擴展（2026-12-16，Phase 1）

CLI `search` 與 MCP `search_spec` 預設會擴展 `src/ieee80211_spec/search_terms.json` 裡的已知術語（EVM、SEM、CFO、
RX sensitivity 與其中文名）；`SpecIndex.search()` 預設仍是原本的嚴格搜尋。題組檔記錄的 `cli_zh` / `agent_en` 結果
（含 `no_match`、`absent`）**一律是嚴格搜尋的基準，不因擴展而改期望值**。擴展另外驗：

- `test_agent_english_search_expanded`：`agent_en` 每筆正向 `expect`（42 筆）在擴展模式下仍要在前 5 筆。
  `absent` 與 `no_match` 只描述嚴格搜尋，擴展後找到算改善，不算失敗（例：G28「HE-MCS 11 EVM」）。
- `test_chinese_terms_expanded`：中文名 / 縮寫（`EVM 限制`、`最低靈敏度`、`頻譜遮罩`、`中心頻率誤差` 等）要找到同主題英文查詢
  找到的條文或表格，且嚴格搜尋的結果都在擴展結果裡。題目寫在 `tests/test_golden_retrieval.py` 的 `EXPANDED_CHINESE`
  （不改題組檔格式）。
- 未對應的詞照原樣必須出現：「11be EVM 限制」不帶 `--spec` 時 11be 是必要詞，多半沒有結果；請用 `--spec 11be` 查「EVM 限制」。
