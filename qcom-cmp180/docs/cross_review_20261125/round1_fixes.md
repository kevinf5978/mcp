# 第一輪回應與設計修正

標記：接受 / 部分接受 / 待使用者裁定。未跑任何程式或儀器檢查（設計階段，無實作）。

## 1. RX 讀結果會停止 RX（Blocker）— 待使用者裁定
- 查證：參考 driver 的計數只在 stop-RX 回應中取得（`qualcomm_wlan_driver.py:2166-2199` `_stop_rx` 呼叫
  `wlan_rx_control.stop_rx` 後才 `QLIB_FTM_WLAN_TLV2_GetRspParam("goodPackets"/"rssi")`；`wlan_rx_get_result` :2201-2227 先 `_stop_rx()`）。
  目前沒有「不中斷讀計數」的已知 TLV2 指令。
- 設計修正（暫定，待裁定）：刪除 `dut_rx_result`，改由 `dut_rx_stop` 停止 RX 並回傳本輪結果。tool description 寫明
  「讀 RX 結果 = 結束本輪 RX」，agent 需在使用者要求讀結果時告知此點。下一個量測點需重新 `dut_rx_start`。
- 替代：先在目標 DUT 上查證有無不中斷讀取的方式（需 bench / Qualcomm 文件）。

## 2. 有限 N 包的完成語義（Blocker）— 接受
- `cmp180_generate(..., packet_count)` 定義為「有限 burst」：ARB 重複次數 = packet_count / 每檔 frame 數（需整除，否則拒絕並說明）。
  burst 播完後產生器狀態仍為 ON（RF 開、無封包），不視為停止；停止仍只由 `cmp180_generator_off`。
- packet 定義為 PPDU（每 PPDU 1 個 MPDU，mpdu-count 固定 1）。
- 每檔 frame 數：自產檔由產生參數得知；library1 檔需從檔案/儀器讀取（方法待 bench 確認，見已知待確認）。
- 完成判斷：查詢 ARB 播放狀態直到完成，回傳實際送出數（重複次數 × frame 數）與完成狀態；未確認完成時回傳「未完成/未知」，不給 PER。

## 3. 每次測試的計數邊界（Major）— 接受
- 一輪 RX = `dut_rx_start`（DUT 清計數）→ 一或多個 burst → `dut_rx_stop`（回傳本輪 good packets、RSSI）。
- server 為每輪記錄：本輪各 burst 的實際送出總數與完成狀態；`PER = 1 − good / sent`。
- 無效情況不算 PER，回傳原始數值並標示原因：sent = 0、burst 未確認完成、good > sent（例：收到其他來源封包）。
- DUT 端 RX filter 與 waveform MAC 位址需一致（參考 driver 用 filter mode + 位址 01:00:00:C0:FF:EE，
  `qualcomm_wlan_driver.py:2121-2132`），納入 waveform 規格（見 9）。

## 4. DUT / ABI 支援範圍（Blocker）— 部分接受，驗收條件變更待使用者裁定
- 接受設計：首版定義支援矩陣（晶片、連線方式、FTM 前置條件、QMSL DLL 版本、位元數）；啟動時讀 DLL 檔案版本，
  不在矩陣內就拒絕控制並說明支援的版本。分別交付 x86 / x64 exe，README 說明怎麼選。
- 驗收 1 改為「在支援矩陣內成立」屬驗收條件變更 → 待使用者裁定（與 DUT 類型 WCN / QCN 一起決定）。

## 5. 輸入不足以唯一決定 RF 設定（Major）— 接受
- `dut_tx_start` / `dut_rx_start` / `cmp180_*` 參數改為：band（2.4 / 5 / 6 GHz）、channel（定義為 IEEE 中心頻道號，
  與參考 driver `_get_center_frequency_mhz(band, channel)` 一致）、bandwidth、standard、mcs、nss；GI、LTF、coding、
  packet length 有預設值並在回傳中列出。
- 每個 tool 回傳完整解析後設定（含頻率 MHz）。歧義或不合法組合直接拒絕並說明缺什麼，不猜。

## 6. RF 路由與功率參考面（Major）— 接受設定部分；量測正確性驗收待使用者裁定
- 客戶設定增加：CMP180 SCPI port（smart channel 時非 5025）、量測 connector、產生器 connector、
  兩個方向各自的外部衰減（線損），DUT chain。啟動時以 `CATalog:TENVironment:CONNectors?` 等查詢確認 connector 存在。
- 每次量測回傳使用的 connector 與衰減值。
- 「量測數值正確」的驗收方式（容許誤差、參考證據）屬新驗收條件 → 待使用者裁定。

## 7. 狀態不能只有開/關（Major）— 接受
- 狀態值：on / off / unknown，附最後確認時間與來源（CMP180 以 SCPI 查詢儀器實際狀態；DUT 無查詢方式時為
  「最後成功指令」，指令逾時或錯誤後為 unknown）。
- server 啟動時 DUT 狀態為 unknown（不是 off）。
- 指令逾時回傳「可能已執行」，tool description 明示 agent 不可自動重送 burst。
- 停止失敗時回報失敗與目前狀態 unknown，不依本地旗標報已停止。

## 8. 控制互斥與衝突（Major）— 部分接受
- 接受：以 OS named mutex（以 DUT 識別 + CMP180 位址/port 命名）防止兩個 server 同時控制同一設備；拿不到就拒絕並說明。
- 接受：狀態轉移規則 — 同一 DUT TX 開啟中要求 RX（或反之）→ 拒絕，提示先停止（不自動停，維持驗收 3）；
  重複 start → 拒絕並回傳目前設定；運行中改參數 → 需先停止。
- 不採納「偵測 GUI 外部修改」：每次量測前 server 都重新下完整設定並在結果中回傳讀回值，GUI 上的修改會被覆蓋且可在結果看到，
  不另建偵測機制（理由：需求要求「顯示」GUI，未要求在 GUI 操作；偵測需輪詢所有相關設定）。

## 9. 檔名存在不代表可用（Major）— 接受
- waveform 規格欄位：standard、bandwidth、mcs、nss、GI、LTF、coding、packet length、MAC 位址（需與 DUT filter 一致）。
- 比對規則：依命名規則完整比對所有欄位；0 個 → 「不存在」；多個 → 「不唯一」並列出候選，不自動選。
- 載入後以 `SOURce:GPRF:GEN1:ARB:FILE:OPTion?` 取得所需選項，與 `*OPT?` 比對；缺選項 → 「缺授權」並列出選項名
  （WLAN：CMP-KW350 a/b/g/n/p/ac、KW351 ax、KW352 be、KW353 bn；來源 `CMP180_LOOPBACK_SCPI_20261112.md:342-349`）。
  載入失敗 → 「檔案無效」。四種錯誤分開回報。
- `user_gen_wv` 同名檔：檔名已編碼所有規格欄位，同名即重用；不覆寫（覆寫需使用者同意，沿用產生工具的 `--overwrite` 規則）。

## 10. WinIQSIM2 fallback 前置條件（Major）— 接受；自動產生是否先問使用者待裁定
- 分開檢查並回報：未安裝 / 已安裝未啟動 / 連不上 socket / ARB instrument 不是 CMP180 / 缺 CMP180 KW 授權。
- 產生工具程式碼在 build 時打包進 exe，執行時不依賴外部 Python。
- 產生工具會 preset WinIQSIM2 WLAN application（覆蓋未儲存設定）：是否在自動產生前先徵得使用者同意 → 待使用者裁定。
- 新發現：CMP180 機上 waveform creator（CMP-KW101，WinIQSIM2 指令集，raw socket port 5124，
  `CMP180_LOOPBACK_SCPI_20261112.md:103`）可作為不需 PC 端 WinIQSIM2 的產生方式 → 是否納入待使用者裁定。

## 11. 開瀏覽器不等於看到 GUI（Major）— 接受；驗收 7 的客戶端清單待裁定
- 每次控制 CMP180 的回傳都附可點擊 GUI URL；開瀏覽器失敗只在回傳中另列 GUI 狀態，不影響 RF 操作結果。
- 支援的執行位置：MCP server 在客戶本機互動桌面上以 stdio 執行；不支援遠端 / 無桌面環境開瀏覽器（仍回 URL）。
- 驗收 7 指定哪兩個客戶端與版本 → 待使用者裁定；驗證內容為完整 TX、RX、停止、錯誤、GUI 流程。

## 修正後的 tool 清單
| Tool | 作用 |
|---|---|
| `dut_tx_start(band, channel, bandwidth, standard, mcs, nss, power, ...)` | DUT 開始發射 |
| `dut_tx_stop()` | DUT 停止發射 |
| `dut_rx_start(band, channel, bandwidth, standard, mcs, nss, ...)` | DUT 進入 RX 並清計數，開始一輪 RX |
| `dut_rx_stop()` | 結束本輪 RX，回傳 good packets、RSSI、本輪送出數、PER 或無效原因 |
| `cmp180_measure_tx(band, channel, bandwidth, standard, expected_power, ...)` | 量測並回傳數值、connector、衰減 |
| `cmp180_generate(band, channel, level, waveform 規格, packet_count)` | 有限 burst，回傳實際送出數與完成狀態 |
| `cmp180_generator_off()` | 關閉產生器 |
| `show_cmp180_gui()` | 重新開啟 GUI，回傳 URL |
