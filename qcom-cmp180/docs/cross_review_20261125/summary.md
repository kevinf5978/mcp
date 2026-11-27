# 待審：Qualcomm DUT WLAN TX/RX + CMP180 自然語言控制工具（設計方案，尚未實作）

## 需求（使用者原話整理）

- 客戶的 Qualcomm DUT 已接上 R&S CMP180。客戶想用自然語言：讓 DUT 發射 WLAN 訊號（原本用 QRCT 手動操作），
  再控制 CMP180 量測該訊號。
- 工具給客戶使用。客戶電腦只會安裝 Qualcomm 環境（QPST / QDART / QRCT），不會安裝公司內部測試框架（WMT）、
  Python 或 R&S VISA。
- 客戶可能使用 Claude 以外的 AI agent（例：VS Code Copilot、Cursor、Codex）。
- 是否停止 DUT TX（以及 RX、CMP180 產生器）由客戶用自然語言決定。
- 也要支援 RX。
- 控制完 CMP180 後，要把 CMP180 web GUI 顯示給使用者看。
- RX waveform 預設用 CMP180 上的 library1；沒有的話用 WinIQSIM2 產生。WinIQSIM2 是客戶選裝。

## 驗收條件（可觀察）

1. 客戶電腦只安裝 Qualcomm 環境 + 一個支援 MCP 的 AI agent，就能完成：DUT WLAN TX + CMP180 量測，
   以及使用 library1 waveform 的 RX（PER）測試。不需要 Python、VISA、WMT、WinIQSIM2。
2. 客戶用自然語言指定 channel / bandwidth / standard / rate / power，DUT 以該設定發射；CMP180 量測並回傳數值結果。
3. DUT TX、DUT RX、CMP180 產生器只在客戶用自然語言要求時停止；工具本身不自動停止（量測失敗時也不停）。
4. RX：DUT 進入 RX、CMP180 送出 N 個封包、回傳 DUT 收到的封包數與 PER。
5. RX waveform 先在 CMP180 library1 找；找不到時，若客戶電腦上 WinIQSIM2 正在執行，就產生並上傳到 CMP180 後使用；
   否則回傳錯誤訊息，說明缺哪個 waveform、需要安裝 WinIQSIM2、CMP180 需要哪種授權。
6. 控制 CMP180 後，使用者能看到 CMP180 web GUI。
7. 在 Claude Code 以外至少兩種 MCP 客戶端可用。
8. 錯誤訊息說明哪裡錯、怎麼修。

## 設計方案

### 架構
- 單一 MCP server，傳輸用 stdio。
- 以 Python 撰寫，用 PyInstaller 打包成單一 exe，客戶不需安裝 Python。exe 位元數需與客戶的 QMSL DLL 一致
  （QMSL 有 32-bit 與 64-bit 版本）。
- DUT 控制：用 ctypes 載入客戶 QDART 安裝目錄中的 QMSL DLL（預設路徑，可由設定覆寫）；DLL 不隨工具發佈
  （Qualcomm 授權）。只實作需要的 QMSL 呼叫：connect、WLAN TX configure/start/stop、RX start/result/stop、disconnect。
  已知 QMSL API 會隨 DLL 版本不同而變化（公司內部框架依 DLL 檔案版本選不同 wrapper，見
  `C:/0_Kevin_Task/1_WMT_2_0/rs-wmt-qualcomm-lteccells/rswmt/qualcomm/driver/helpers/qmsl_loader.py`；
  WLAN TX/RX 呼叫順序可參考同 repo `rswmt/qualcomm/driver/qualcomm_wlan_driver.py` 的
  `wlan_tx_configure` / `wlan_tx_start` / `wlan_tx_stop` / `wlan_rx_configure`）。這些只作參考，不 import。
- CMP180 控制：SCPI over raw TCP socket（port 5025），不需 VISA。
- 不操作 QRCT GUI 與 CMP180 web GUI 的畫面（不做 GUI 自動化）。

### Tools
| Tool | 作用 |
|---|---|
| `dut_tx_start(channel, bandwidth, standard, rate, power)` | DUT 開始發射，持續到 `dut_tx_stop` |
| `dut_tx_stop()` | DUT 停止發射 |
| `dut_rx_start(channel, bandwidth, standard)` | DUT 進入 RX 並清除計數 |
| `dut_rx_result()` | 讀 DUT 收到的封包數與 PER |
| `dut_rx_stop()` | DUT 結束 RX |
| `cmp180_measure_tx(...)` | CMP180 量 power / EVM 等，回傳數值 |
| `cmp180_generate(frequency, level, waveform, packet_count)` | CMP180 送 WLAN 封包 |
| `cmp180_generator_off()` | 關閉產生器 |
| `show_cmp180_gui()` | 重新開啟 CMP180 web GUI |

- 每個 tool 的回傳都附目前狀態（DUT TX 開/關與設定、DUT RX 開/關、CMP180 產生器開/關），只告知、不自動處理。
- 參數驗證、channel→頻率換算在 server 內完成；參數意義、結果欄位與單位寫在 tool description。
- 不提供 server 端自動停止機制。
- Sensitivity 掃描由 AI agent 反覆呼叫 `cmp180_generate` + `dut_rx_result` 完成，server 不提供掃描 tool。

### CMP180 web GUI 顯示
- 每個 session 第一次控制 CMP180 時，server 用客戶預設瀏覽器開啟 CMP180 web GUI URL（`http://<CMP180 IP>/`），
  同一 session 不重複開新分頁；`show_cmp180_gui` 供使用者要求時重新開啟。
- 不採用截圖回傳（各 AI agent 對 tool 回傳圖片的支援不一致，且非即時）。

### RX waveform
- 每次以 SCPI 列出 CMP180 `@WAVEFORM/library1` 的實際檔案，依團隊 library 命名規則（例 `KV353_lib1_WLAN_...`）
  比對所需 waveform。
- 找不到時：若本機 WinIQSIM2 正在執行（raw socket 127.0.0.1:5025），用既有的 WinIQSIM2 產生工具
  （`C:/0_Kevin_Task/winiqsim2-mcp`，純 Python 標準函式庫，非 WMT）產生 .wv 並上傳到 CMP180
  `@WAVEFORM/user_gen_wv`；否則回錯誤訊息（缺哪個 waveform、需安裝 WinIQSIM2、CMP180 需 KW 授權）。

### 交付物
| 交付物 | 對象 | 必要性 |
|---|---|---|
| MCP server exe | 所有客戶 | 必要 |
| README（各 AI agent 的 MCP 設定範例：Claude Code、VS Code Copilot、Cursor、Codex） | 所有客戶 | 必要 |
| SKILL.md（流程與判讀知識） | 支援 Agent Skills 的 agent | 選用 |
| Claude Code plugin（exe + MCP 設定 + Skill） | Claude Code 使用者 | 選用 |

- 客戶需設定：CMP180 IP、DUT 連線方式、QMSL DLL 路徑（不在預設位置時）。

### 尚未決定
- DUT 類型：手機/PC 的 WCN 晶片（USB diag，經 QPST）或 AP 的 QCN 晶片（ethernet FTM daemon）；決定 QMSL 連線方式。
- 程式碼放哪個 repo（不放在 WMT 相關 repo）。

## 環境限制與已查到的事實

- 作業系統：Windows。
- R&S 文件（CMP200 / CMX500 manual「Downloading waveform file libraries」）：KV 選項只能播放 R&S library 的檔案，
  不能播放自己產生的檔案；自產 waveform 需要對應 KW 選項（Bluetooth 為 KW310；WLAN 對應選項名稱未查到）。
  來源整理見 `C:/0_Kevin_Task/winiqsim2-mcp/docs/research/CMP180_BT_MEASUREMENT_20261116.md:242`、
  `C:/0_Kevin_Task/winiqsim2-mcp/docs/research/CMP_UWB_MEASUREMENT_20261116.md:53`。
- CMP180 library1 路徑 `@WAVEFORM/library1` 已在同型 CMP180 實機載入成功：
  `C:/0_Kevin_Task/winiqsim2-mcp/docs/CMP180_LOOPBACK_SCPI_20261112.md:82-97`。
- WinIQSIM2 產生工具的前提與流程：`C:/Users/Fang_Ke/.claude/skills/winiqsim2-waveform/SKILL.md`。
- R&S 儀器 raw socket SCPI 不需 VISA：`C:/0_Kevin_Task/winiqsim2-mcp/docs/SCPI_REFERENCE_20261112.md:55`。
