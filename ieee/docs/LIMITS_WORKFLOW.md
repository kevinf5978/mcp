# 限值資料的檔案格式與建表流程（2026-11-25）

給維護 `limits/` 限值資料的工程師。資料格式本身見 `LIMITS_JSON_SCHEMA_0_2.md`，範圍見 `COVERAGE_LIST.md`；
這份文件說明檔案放哪裡、核對紀錄怎麼寫、用哪些指令檢查與匯出。程式在 `src/ieee80211_spec/limits.py`。

## 1. 檔案位置

| 內容 | 位置 | 進 git |
|---|---|---|
| 檔案層欄位（schema_version、dataset_version、sources、invalid_combinations） | `limits/dataset.json` | 是 |
| 限值記錄（數值 + 出處 + 自寫摘要，不含 IEEE 原文） | `limits/records/*.json`（每檔一個 JSON 陣列） | 是 |
| 覆蓋清單（應有哪些記錄，獨立於實際資料） | `limits/coverage.json` | 是 |
| 核對紀錄（不含原文） | `<data 資料夾>/verification/<verification_id>.json` | 否 |
| 核對證據附件（頁面圖片、裁切圖、抽出文字） | `<data 資料夾>/verification/evidence/` | 否 |
| 候選數值草稿（尚未核對） | `<data 資料夾>/drafts/` | 否 |
| 匯出的限值表 | `<data 資料夾>/export/ieee80211_limits.json`（`--out` 可改） | 否 |

尚未核對的候選數值**不得**寫成帶 `limit` 的記錄；核對完成後才在 `limits/records/` 建立 `verified` 記錄。

## 2. 覆蓋清單 `limits/coverage.json`

```json
{"items": [{"id": "11ax.evm.su_mu.mcs9", "standard": "11ax", "metric": "evm",
            "applies_to": {"ppdu_format": ["HE_SU", "HE_ER_SU", "HE_MU"], "mcs": [9], "dcm": false}}],
 "excluded": [{"item": "11ax.tb.symbol_clock_compensation", "reason": "非數值要求：symbol clock 依 CFO 相同 ppm 補償"}]}
```

匯出時逐項比對：每一項都要有同 id、同 standard / metric / applies_to 的記錄，正式發布還要求狀態是
`verified` 或 `not_applicable`。清單依 `COVERAGE_LIST.md` 的規則展開，不得從已建的記錄反推。
檔案只能有 `items` 與 `excluded`，項目欄位封閉、id 唯一；正式發布時 `items` 不得為空。

## 3. 核對紀錄 `<verification_id>.json`

```json
{"verification_id": "v-11ax.evm.su_mu.mcs9-1",
 "record_id": "11ax.evm.su_mu.mcs9",
 "record_sha256": "<limits-hash 指令的輸出>",
 "dataset_version": "2026-11-25.1",
 "sources": [{"doc_id": "IEEE Std 802.11-2024", "file_sha256": "<與 dataset.json sources 相同>"}],
 "locator": "row 256-QAM 5/6, column SU / ER SU / MU",
 "evidence": [{"kind": "page_image", "path": "evidence/80211-2024_p4326.png", "render_scale": 1.6, "crop": null}],
 "checked": ["value", "sign", "unit", "comparison", "mcs_mapping", "conditions", "footnotes", "page_split"],
 "result": "confirmed",
 "corrections": "",
 "interpretation_ref": null,
 "checked_by": "claude-opus-5.5", "checked_at": "2026-11-25", "method": "與原頁圖片逐格比對",
 "spot_checked_by": null, "spot_check_result": null,
 "draft_from": {"index_version": "<索引版本>", "tool_commit": "<建草稿時的 commit>"}}
```

- `record_sha256` 是記錄內容（不含 `verification_id`）的 SHA-256；記錄一改，舊核對自動失效，要重新核對。
- `result` 只有 `confirmed` 才能通過匯出；`difference` / `unresolved` 要先修正記錄或標成 `missing_source`。
- `sources` 必須**正好**列出記錄 `source_refs` 引用到的每一份文件，`file_sha256` 與 `dataset.json` 一致；換掉任何一份
  被引用的 PDF（重新下載雜湊也會變），舊核對就失效，要確認內容後重新核對。
- 欄位封閉、型別固定（`checked` 是非空文字陣列、`result` 只能是 confirmed / difference / unresolved 等）；
  `verification_id` 必須與檔名、記錄一致。
- 紀錄本身不寫原文；需要時用 `evidence` 的路徑指向 repo 外的圖片。
- 抽查（Codex 或使用者）回到原頁後填 `spot_checked_by` / `spot_check_result`；發現錯誤時，擴查同一張表或同一生成規則的其他記錄。

## 4. 流程

1. 草稿：從索引的表格或查證筆記取候選數值，寫到 `<data>/drafts/`（不進 git）。
2. 核對：對原頁圖片逐格比對（數值、正負號、單位、比較方向、MCS 對應、適用條件、註腳、跨頁續接）。
3. 建立記錄：在 `limits/records/` 寫 `verified` 記錄（或 `not_applicable` / `missing_source`），用 `limits-hash` 取得雜湊，
   在 `<data>/verification/` 寫核對紀錄。
4. 檢查：`limits-check`。依序檢查：先格式與契約規則（含使用者裁定，例如 EHT 打洞記錄必須帶 interpretation、
   TB 絕對功率準確度必須 manual_required），通過後才檢查核對紀錄，最後檢查覆蓋清單；每一階段把問題一次列完。
5. 匯出：`limits-export`（草稿，會列出仍開著的覆蓋項）；`limits-export --release` 只在所有覆蓋項都通過時才寫檔。
   任何失敗都不會動到既有的匯出檔。

## 5. 指令

`ieee80211-spec` 代表 `.venv\Scripts\python.exe -X utf8 -m ieee80211_spec.cli`（`$env:PYTHONPATH = "src"`），data 資料夾由
`--data-dir` 或 `IEEE80211_SPEC_DATA` 指定。

```powershell
ieee80211-spec limits-hash 11ax.evm.su_mu.mcs9          # 記錄內容雜湊（寫核對紀錄用）
ieee80211-spec limits-check                              # 預設 --limits-dir limits、--coverage limits/coverage.json
ieee80211-spec limits-export                             # 草稿匯出到 <data>/export/ieee80211_limits.json
ieee80211-spec limits-export --release --out <path>      # 正式發布（有任何開著的覆蓋項就拒絕）
```
