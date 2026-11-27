# 第二輪回應與設計修正

## 2 + 新問題「burst 完成與重複 start 衝突」— 接受，改播放模式定義
- 查證：Baseband ARB 只有連續播放（TONCe / Autostart）；`ARB:REPetition/CYCLes` 在 CMP 家族文件未找到
  （`CMP180_LOOPBACK_SCPI_20261112.md:126,136-138`）。有限次數只能用 Sequencer：`SEQuencer:NREPetition <n>`（1..10000）+
  `SEQuencer:REPetition SINGle`；完成狀態 `RDY` = 「ARB sequencer 處理完並關閉」（:132, :154-163），已在 CMP180 實機用過。
- 第一輪「burst 完成後仍 ON」更正為：有限 burst 用 Sequencer SINGle，完成後狀態 RDY（儀器自行結束這次有限播放）。
- 產生器分兩種操作，tool 分開：
  - `cmp180_generate_burst(..., packet_count)`：Sequencer SINGle；以 `SEQuencer:STATe:ALL? <timeout>,STOP` 等到 RDY 才回傳「完成」；
    逾時回傳 unknown 與「可能仍在播放」，不給送出數。RDY 後允許再次呼叫（新 burst、可改 level），不算重複 start。
  - `cmp180_generate_continuous(...)`：Baseband ARB 連續播放，直到使用者要求 `cmp180_generator_off`。運行中重複呼叫 → 拒絕並回傳目前設定。
- 產生器狀態：off / continuous / burst_running / burst_complete(RDY) / unknown。
- 送出數 = NREPetition × 每檔 PPDU 數；每檔 PPDU 數必須來自已核對的規格（見 9）；未知 → 不提供 burst（拒絕並說明）。
- 有限 burst 由儀器在完成後自行結束，是否違反驗收 3「產生器只在客戶要求時停止」→ 列入待使用者裁定（建議：客戶要求「送 N 包」即授權有限播放）。

## 3. 計數重設 / 溢位 / 重複讀取 — 接受，改為 bench 前置驗證
- 重複讀取：計數只能由 `dut_rx_stop` 取得一次（每輪一次），不存在重複讀取路徑。
- 「`dut_rx_start` 清計數」改為待 bench 驗證的假設，不寫成事實。首版驗證方法：rx_start → 不送封包 → rx_stop 應為 0；
  rx_start → burst N → rx_stop → rx_start → 不送 → rx_stop 應為 0。驗證不通過 → 改為以 stop 前後差值計算或列為不支援。
- 溢位：單輪送出上限 = 10000（NREPetition 上限）× 每檔 PPDU 數，server 拒絕超過 DUT 計數範圍的請求；DUT 計數位寬待 bench 確認。

## 5. rate 表達 — 接受
- 參數 `rate` 依 standard 定義：11b → Mbps {1, 2, 5.5, 11}；11a/g → Mbps {6, 9, 12, 18, 24, 36, 48, 54}；
  11n/ac/ax/be → `mcs` + `nss`。不合 standard 的 rate 拒絕。回傳解析後設定。

## 6. 功率參考面 — 接受
- 所有功率值（產生器 level、expected power、量測回傳 power）定義在 DUT 端（DUT 天線埠 / 纜線 DUT 端）。
- 補償由儀器套用：產生器與量測各設 `RFSettings:EATTenuation`（線損），因此 CMP180 web GUI 顯示的數值與 tool 回傳一致。
- 回傳同時列出使用的 EATTenuation 值。

## 7 + 新問題「unknown 沒有轉移規則」— 接受
- DUT 狀態 unknown 時：拒絕 `dut_tx_start` / `dut_rx_start`，說明需先由使用者明確要求停止（`dut_tx_stop` / `dut_rx_stop`
  在 unknown 時允許執行）；停止成功後狀態才回到 off。不自動停止。

## 8 + 新問題「mutex 鎖組合」— 接受
- 改為各資源各自一個 named mutex：DUT（連線識別）、CMP180 通道（IP:port）。固定順序取得（DUT → CMP180），任一失敗就釋放已取得的鎖並拒絕。
- 同一程序內 tool 呼叫序列化（單一工作執行緒，一次處理一個 tool）。
- 量測期間 GUI 被手動修改：無法由 server 保證。處理：README 與 tool description 註明「量測期間不要在 GUI 改設定」，
  結果附讀回值；不做持續偵測 → 列入爭議由使用者裁定是否需要更強保證。

## 9 + 新問題「同名即重用不成立」— 接受
- 不再以檔名解析當作完整規格。waveform 選用依「已核對規格表」：
  - library1：server 內建一份 library1 檔名 → 完整規格（含 MAC、每檔 PPDU 數、MPDU count、實際 LEN）的對照表；
    表中沒有或欄位未知的檔案不使用。對照表內容需先由 R&S library 文件或 bench 核對（目前沒有）→ 列為首版前置工作。
  - 自產檔：server 固定產生參數（MAC 01:00:00:C0:FF:EE 對應 DUT filter、frames 固定、MPDU count 1），並用 server 專屬
    檔名前綴；重用前以 `ARB:SAMPles?` / `ARB:CRATe?` 與該參數應得值核對，不符就不重用（也不覆寫，回報衝突）。
- 錯誤分開：不存在（無候選）/ 規格未核對或不符（有候選但不可用）/ 缺授權 / 檔案無效 / 播放失敗。
- 播放有效性：載入後 `RELiability:ALL?` 第一欄 0、`SYSTem:ERRor:ALL?` 無錯誤（:140-152）；否則回報播放失敗與 reliability 值。

## 10 — 接受；5124 更正
- WinIQSIM2 檢查：連 127.0.0.1:5025 後先 `*IDN?` 確認是 WinIQSIM2 與版本（避免 5025 是其他程式），
  再檢查 ARB instrument 為 CMP180、輸出目錄存在且可寫；各自回報。
- 更正：port 5124 與 KW101 遠端介面的依據來自 PVT360A 文件，CMP180 未查到（:103-104）。改為「候選方式，CMP180 介面與 port 待確認」。

## 修正後 tool 清單
| Tool | 作用 |
|---|---|
| `dut_tx_start` / `dut_tx_stop` | DUT TX |
| `dut_rx_start` / `dut_rx_stop` | 一輪 RX；stop 回傳 good packets、RSSI、本輪送出數、PER 或無效原因 |
| `cmp180_measure_tx` | TX 量測（DUT 端功率參考面） |
| `cmp180_generate_burst` | 有限 N 個 PPDU，完成 = RDY |
| `cmp180_generate_continuous` | 連續播放，直到使用者要求關閉 |
| `cmp180_generator_off` | 關閉產生器 |
| `show_cmp180_gui` | 重新開啟 GUI，回傳 URL |
