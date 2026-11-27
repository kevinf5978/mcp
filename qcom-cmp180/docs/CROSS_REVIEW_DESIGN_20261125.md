# Cross Review：qcom-cmp180-mcp 設計（2026-11-25）

- 輪數：3 / 3　第二 Agent：Codex CLI 0.171.0-alpha.13（read-only sandbox）　終止原因：達上限
- 檢查：設計階段，無程式；pytest / pylint / mypy 未跑；無 bench 實測。
- 各輪原文：[cross_review_20261125/](cross_review_20261125/)（summary、round1~3_reviewer、round1~2_fixes、known_risks）
- 定案設計：[DESIGN_20261125.md](DESIGN_20261125.md)
- 注意：審查時部分事實引用 RS-WMT 程式；之後依使用者指示與 WMT 脫鉤，依據已改為 Qualcomm 官方範例與說明檔（見 DESIGN §5.1、§9）。
  本報告與 `cross_review_20261125/` 保留原樣作為紀錄。

## 已採納並修正

1. 輸入歧義：加 band；channel = IEEE 中心頻道；rate 依 standard（11b、11a/g 用 Mbps，HT 以上 mcs+nss）；歧義拒絕。
2. RF 路由：SCPI port（smart channel）、量測 / 產生器 connector、各方向線損、DUT chain；啟動時核對 connector。
3. 功率參考面：DUT 端，儀器 EATTenuation 補償。
4. 狀態 on / off / unknown + 確認時間與來源；逾時回「可能已執行」，不自動重送 burst。
5. unknown 轉移：unknown 時拒絕 start；stop 只把該模式轉為 off。
6. 互斥：DUT 與 CMP180 通道各自 named mutex，固定順序；同程序序列化。
7. 產生器分有限 burst（Sequencer，RDY = 完成）與連續播放。原設計「burst 完成後仍 ON」有誤，已更正。
8. 送出數公式限單一清單項目、ACYCles=1、已核對 PPDU 數，且需 bench 計數驗證。
9. PER 無效條件：sent = 0、burst 未確認完成、與連續播放重疊、good > sent、超過計數上限。
10. 計數驗證方法：前一輪非零、下一輪不送應為 0；位寬未驗證前單輪上限 65535。
11. waveform 依已核對規格表選用；錯誤分類（不存在 / 規格不符 / 缺授權 / 檔案無效 / 播放失敗）。
12. 播放有效性在實際啟動後檢查。
13. 自產檔重用需可信產生紀錄 + 檔案雜湊。
14. WinIQSIM2 前置檢查（`*IDN?`、ARB instrument、輸出目錄）與分類回報；產生程式 build 時打包。
15. GUI：回傳一律附 URL；開瀏覽器失敗不影響 RF 結果。
16. 證據更正：port 5124 / KW101 遠端介面只有 PVT360A 文件依據。

## 使用者裁定（2026-11-25）

| # | 項目 | 裁定 |
|---|---|---|
| 1 | 讀 RX 結果會結束 RX | 接受；tool 說明寫明 |
| 2 | 「送 N 包」後儀器自行結束（RDY） | 視為已授權有限播放 |
| 3 | DUT 範圍與連線 | WCN、QCN、QCC、IPQ；QMSL 用客戶 QDART 內的版本；連線用 QUTS；驗收 1 限支援矩陣內 |
| 4 | 量測正確性 | 以 IEEE 802.11 範圍為主 |
| 5 | 驗收用 agent | Gemini、ChatGPT、Cursor（另含 Claude Code） |
| 6 | WinIQSIM2 產生前 | 先徵得使用者同意 |
| 7 | CMP-KW101 | 後續研究，不進首版 |
| 8 | 量測期間 GUI 手動修改 | 說明中提醒 + 結果附讀回值，不做偵測 |
| 9 | 程式位置 | 新 repo（本 repo） |

## 審查後查到的事實

- ChatGPT 桌面版支援本機 stdio MCP server，設定與 Codex CLI / IDE 擴充共用 `~/.codex/config.toml`；網頁版不讀本機設定；
  `tool_timeout_sec` 預設 60 秒（https://learn.chatgpt.com/docs/extend/mcp）。

## 主方已知但 Codex 未提到的風險

- PyInstaller exe 在企業防毒環境可能被誤判。
- 大量 burst 可能超過 agent 的 tool timeout（ChatGPT 預設 60 秒）。
- 部分 agent 的 sandbox 可能禁止 stdio server 開瀏覽器（以回傳 URL 備援）。
