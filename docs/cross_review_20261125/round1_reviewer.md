1. **Blocker｜Tools、驗收 3／4：RX 結果讀取與「不得自動停止」衝突**
   - **失敗情境：**客戶要求讀取 PER，未要求停止 → 若沿用參考流程，讀取結果會停止 RX；下一次只呼叫 `cmp180_generate` + `dut_rx_result`，DUT 已不在接收。
   - **依據：**[qualcomm_wlan_driver.py:2201](/C:/0_Kevin_Task/1_WMT_2_0/rs-wmt-qualcomm-lteccells/rswmt/qualcomm/driver/qualcomm_wlan_driver.py:2201) 明確呼叫 `_stop_rx()`，回傳的是 good packets 與 RSSI，並非 PER。
   - **修正：**先在目標 DUT／DLL 證明能不中斷讀取計數；若不能，必須修改驗收 3，明定一次 RX 測試授權哪些停止／重啟動作。不能以讀完立即重啟宣稱「沒有停止」。

2. **Blocker｜Tools、驗收 3／4：有限 N 包的完成語義未定義**
   - **失敗情境：**要求送 100 包，但 waveform 內含多個 frame，或使用連續播放模式 → 實際送出超過 100 包；若為滿足「不停」持續播放，PER 的分母即失效。
   - **修正：**區分「RF／產生器啟用」、「burst 正在播放」與「N 包已送完」。明定自然語言要求 N 包包含有限播放完成的授權，並定義 packet 是 PPDU 或 MPDU、waveform 每輪包含幾包、如何確認完成。驗收必須核對實際發送數，不能只看設定值。

3. **Major｜Sensitivity 掃描、`dut_rx_result`、驗收 4：缺少每次測試的計數邊界**
   - **失敗情境：**第一個功率點送 100 包、收到 90；第二點送 100 包、收到 50 → 累積計數為 140，若除以第二點的 100 得到負 PER；若除以累積 200，則把第二點錯報為 30% PER。
   - **修正：**每次 burst 綁定測試識別碼、計數基準、實際發送數及完成狀態，明定 `PER = 1 − 本輪有效接收數／本輪發送數`。涵蓋零包、計數重設／溢位、重複讀取、其他來源封包及接收數大於發送數；資料無效時不得硬裁切成正常百分比。

4. **Blocker｜架構、尚未決定、驗收 1：尚無可驗收的 DUT／ABI 支援範圍**
   - **失敗情境：**客戶有 Qualcomm 環境，但晶片、FTM 韌體或 DLL 版本不在實作涵蓋範圍 → 無法連線，或 ctypes 使用錯誤結構配置造成崩潰。位元數一致不足以保證 ABI 相容。
   - **依據：**[qmsl_loader.py:1](/C:/0_Kevin_Task/1_WMT_2_0/rs-wmt-qualcomm-lteccells/rswmt/qualcomm/driver/helpers/qmsl_loader.py:1) 明確指出不同 QMSL build 的結構配置不同。
   - **修正：**先限定首版晶片／DUT、連線方式、FTM 前置條件、DLL 版本與位元數；未知版本拒絕控制。交付對應 x86／x64 成品及明確選擇方式，驗收 1 改為在列出的支援矩陣內成立。

5. **Major｜Tools、驗收 2：輸入不足以唯一決定 RF 設定**
   - **失敗情境：**輸入 `channel=1, bandwidth=20, standard=11ax` → 未指定頻段，無法唯一決定頻率；寬頻 channel 未區分 primary／center，也可能讓 DUT 與 CMP180 設到不同頻率。`rate` 未區分 Mbps／MCS／NSS，可能選錯 PHY 設定。
   - **修正：**明定 band、primary／center channel、rate 型別，以及 NSS、GI、coding 等必要設定或固定限制；回傳完整解析後設定。驗收加入歧義輸入與不合法組合，要求拒絕或澄清，不可猜測。

6. **Major｜客戶設定、CMP180 控制、驗收 2／4：缺少 RF 路由與功率參考面**
   - **失敗情境：**DUT 接在另一 smart channel／RF connector，工具固定連 5025 → 控制錯通道或量不到訊號；線損 10 dB 未補償 → RX sensitivity 與 TX power 系統性偏差。
   - **依據：**[CMP180_LOOPBACK_SCPI_20261112.md](/C:/0_Kevin_Task/winiqsim2-mcp/docs/CMP180_LOOPBACK_SCPI_20261112.md) 第 3 節已列出 smart channel、不同 data port、connector 與外部衰減。
   - **修正：**設定需包含通道／port、TX 量測與 RX 發送路由、DUT chain、線損及功率參考面，並驗證可用路由。驗收 2 補上數值有效性、單位、容許誤差及獨立參考證據；「回傳數值」不足以證明量測正確。

7. **Major｜狀態回傳、錯誤處理、驗收 3／8：開／關二值無法表達控制結果不確定**
   - **失敗情境：**啟動命令已執行，但回覆逾時 → 工具回報「關」；agent 重試發送又送一次。或停止命令失敗，卻依本地旗標回報已停止。
   - **修正：**狀態至少包含未知／轉換中、最後確認時間與確認來源；逾時回傳「可能已執行」，不得盲目重試非冪等 burst。補上重啟後狀態重建、停止失敗、連線中斷與部分成功的驗收，保留不自動停止的要求。

8. **Major｜stdio 架構、Tools、GUI：缺少控制互斥與衝突規則**
   - **失敗情境：**兩個 MCP 客戶端各啟動一份 exe，或使用者在 GUI 改頻率 → A 以為量測自己的設定，實際量到 B 的設定；同一 PHY 正在 TX 時要求 RX，也可能隱式終止 TX，違反驗收 3。
   - **修正：**以 DUT／CMP180 通道建立跨程序控制互斥，序列化設定與量測；明定 TX↔RX、重複 start、運行中改參數的合法轉移。衝突時拒絕並說明需要的明確操作；GUI 外部修改需偵測並使既有結果／狀態失效。

9. **Major｜RX waveform、驗收 5：檔名存在不代表適用或可播放**
   - **失敗情境：**library1 找到同 standard／BW／MCS 的檔案，但 GI、coding、NSS、封包長度或聚合方式不同 → 測到非要求條件的 PER；檔案存在但缺播放授權 → 仍被當成可用。
   - **修正：**定義完整 waveform 規格與唯一匹配規則；多個候選不得取第一個。確認選檔結果、需要的選項、儀器具備選項及播放有效性；將「不存在」、「不匹配」、「缺授權」、「檔案無效」分別驗收。對 `user_gen_wv` 也需定義重用及同名衝突政策。

10. **Major｜WinIQSIM2 fallback、驗收 5：啟動中並非充分前置條件，錯誤指引也不準確**
    - **失敗情境：**WinIQSIM2 已開啟，但選取的 ARB instrument 不是 CMP180 → 生成失敗；已安裝但未啟動 → 卻被要求重新安裝。沿用既有工具還可能預設重置使用者未儲存的 application 設定。
    - **依據：**引用的 [SKILL.md](/C:/Users/Fang_Ke/.claude/skills/winiqsim2-waveform/SKILL.md) 明列 CMP180 ARB 選取、輸出目錄限制及 preset 副作用；亦已有 UHR 的 KW353 資訊，因此「WLAN 選項名稱未查到」過於籠統。
    - **修正：**加入服務身分、版本、ARB 選取及輸出目錄檢查；明示 preset 副作用。分開回報未安裝、未啟動、連線失敗、設定不符與缺授權；按受支援 waveform／standard 建立已驗證授權表。明定如何把既有生成程式納入 exe，避免執行時仍依賴外部 Python。

11. **Major｜CMP180 web GUI、驗收 6／7：啟動瀏覽器不等於使用者看到 GUI**
    - **失敗情境：**MCP server 執行於非互動桌面或遠端環境，或 web service 無法連線 → 開啟呼叫成功，但使用者沒有可見 GUI；仍可能被判定通過。
    - **修正：**限定支援的執行位置／桌面環境，開啟失敗時回傳可點擊 URL 與獨立 GUI 狀態，避免把已成功的 RF 操作誤報為失敗而引發重試。驗收 7 指定兩種客戶端及版本，逐一驗證完整 TX、RX、停止、錯誤與可見 GUI 流程；僅能連上 MCP 不算通過。