# IEEE 802.11 標準查詢工具：快速上手

讓 Claude Code 或 Codex 直接查 IEEE 802.11-2024 與 802.11be-2024 的原文：條款、表格、搜尋，每個答案都附標準、條款 / 表號和 PDF 頁碼。
工具在你自己的電腦上執行，不需要連到任何內部伺服器。

## 使用前

- IEEE 標準受版權保護，公司授權只限內部人員依授權用途使用。不要把索引檔、查到的原文或這個工具轉給公司以外的人。
- 查詢結果會送到你使用的 AI 服務（Claude / Codex）。請使用公司核准的帳號。

## 需要

- Windows 64 位元。
- Claude Code 或 Codex（至少一個）。
- 安裝包與共用索引資料夾的路徑（向工具負責人索取）。安裝包有三種：
  - **Claude Code plugin** `ieee80211-spec-<日期>-<版本>-plugin.zip`：只給 Claude Code 用，不用裝 Python，
    更新與移除都用 `claude plugin` 指令（只用 Claude Code 的人建議用這個；已在 Claude Code 2.1.332 測過）。
  - **exe 版** `ieee80211-spec-<日期>-<版本>-exe.zip`：Claude Code 與 Codex 都能用，不用裝 Python。
  - **Python 版** `ieee80211-spec-<日期>-<版本>.zip`：需要 Python 3.12（64 位元，從公司軟體中心或 python.org 安裝，勾選「py launcher」）。
- 三種擇一。改用 plugin 前，若已用 `setup.ps1` 設定過 Claude Code，先執行 `claude mcp remove --scope user ieee80211-spec`，
  否則同一組工具會出現兩次。

## 安裝 Claude Code plugin

1. 把 zip 解壓到自己電腦上的固定位置，例如 `C:\Tools\ieee80211-spec-plugin`。
   不要放在網路磁碟：Claude Code 每次都從這個資料夾執行程式。
2. 開 PowerShell，執行下面兩行。第二行的共用路徑換成負責人給你的；路徑含空白時要用引號括起來：

   ```powershell
   claude plugin marketplace add "C:\Tools\ieee80211-spec-plugin"
   claude plugin install ieee80211-spec@ieee80211-spec-tools --config "index_folder=\\server\share\ieee-index"
   ```

3. 重新開啟 Claude Code。每次啟動時，plugin 會檢查共用索引；有變動才複製到本機（約 47 MB），並先確認複本完整可用才換上。
   共用資料夾連不到時（例如沒連 VPN），照常使用之前複製的索引。
4. 問一句「呼叫 list_specs」，回答列出兩本標準即可使用。

共用路徑打錯或之後要改：在 Claude Code 輸入 `/plugin`，選 Installed → ieee80211-spec → Configure options。

## 安裝 exe 版或 Python 版（一行指令）

1. 把 zip 解壓到固定位置，例如 `C:\Tools\ieee80211-spec`（之後不要搬動，設定裡記的是這個路徑）。
2. 在解壓出的資料夾開 PowerShell，執行（把共用路徑換成負責人給你的）：

   exe 版：

   ```powershell
   powershell -ExecutionPolicy Bypass -File setup.ps1 -IndexFrom \\server\share\ieee-index
   ```

   Python 版：

   ```powershell
   powershell -ExecutionPolicy Bypass -File setup.ps1 -IndexFrom \\server\share\ieee-index -Wheelhouse .\wheels
   ```

   只裝其中一個 client 時加上 `-Client claude` 或 `-Client codex`。

3. 最後看到兩行標準（IEEE Std 802.11-2024、IEEE Std 802.11be-2024）和 `Done.` 就完成了。
4. 重新開啟 Claude Code / Codex，問一句「呼叫 list_specs」，回答列出兩本標準即可使用。

## 怎麼問

直接用中文問，agent 會自己換成標準用語去查，例如：

- 「11ax 2.4G 40M 的發射遮罩是多少？相對遮罩和絕對功率怎麼一起用？」
- 「EHT MCS 13 在 TB PPDU 低功率欄的 EVM 上限？附出處。」
- 「Table 21-24 的 256-QAM 5/6 EVM 是多少，在哪一頁？」

## 看答案時注意

- **找不到不等於標準沒有。** 搜尋要每個關鍵字都出現；查不到時請 agent 換說法，或直接指定條款 / 表號。
- **以原文為準。** 答案會把「原文引用」「計算」「解讀」分開，重要數值請對照答案給的 PDF 頁碼。
- **圖和公式只抽得到文字**，曲線、箭頭、公式要看 PDF 原頁。
- **標準沒給的值，工具不會補**（例如 802.11be Table 36-65 缺 EHT-MCS 8 那一列），也不應拿相鄰 MCS 推算。
- 修訂案裡的 `[+文字+]` / `[-文字-]` 是插入 / 刪除；`^(…)` 是上標（次方或註腳）。

## 更新

- **plugin**：
  - 共用索引更新後，下次開 Claude Code 會自動複製，不用做任何事。
  - 發新版 zip 時：關掉所有 Claude Code 視窗，解壓覆蓋到同一個資料夾，執行
    `claude plugin update ieee80211-spec@ieee80211-spec-tools`，再重新開啟。
- **exe 版 / Python 版**：負責人更新共用索引或發新版 zip 時，關掉 Claude Code / Codex，重新執行同一行 `setup.ps1`。
  索引沒變就不會重複複製；client 設定已存在就不會重複加。

## 常見問題

| 狀況 | 處理 |
| --- | --- |
| `Python 3.12 is not installed` | 改用 exe 版；或安裝 Python 3.12（64 位元），含 py launcher。 |
| exe 被防毒擋下或刪除 | 聯絡 IT 把解壓資料夾加入允許清單，或向負責人索取已簽章的版本。 |
| 第一次問問題等很久 | 剛解壓的 exe 第一次啟動會被防毒掃描（約 10–20 秒），之後約 1–2 秒。 |
| `Cannot replace ... it is in use` | 關掉 Claude Code / Codex 後重跑。 |
| plugin 啟動時顯示 `Cannot read ...\ieee80211_spec.sqlite` | 本機還沒有索引，而共用路徑打錯或沒有權限：用 `/plugin` 的 Configure options 改路徑，再開新的 session。 |
| plugin 啟動時顯示 `... could not be replaced ...` 或 `... replaced while it was being copied ...` | 另一個 Claude Code 視窗正在讀索引，或負責人剛好在更新共用索引。這次沿用舊索引，下次啟動會再更新。 |
| plugin 啟動時顯示 `The IEEE 802.11 index has been locked for N minutes (...)` | 之前的同步被中斷（例如啟動中關掉 Claude Code），留下鎖檔。確認沒有其他 Claude Code 視窗正在啟動後，刪除訊息裡的檔案，下次啟動就會更新。 |
| plugin 顯示 `... cannot be used (...): it is damaged or was built by another version` | 共用索引不能用（損壞、不完整或版本不符），請通知負責人。已經複製過索引的人照常用舊索引；第一次安裝的人要等負責人修好。 |
| `No ieee80211_spec.sqlite in ...` | 共用路徑打錯，或沒有該資料夾的權限。 |
| agent 說沒有這個工具 | 重開 client；Claude Code 可用 `claude mcp get ieee80211-spec` 檢查設定。 |
| 已經設定過但路徑錯了 | 先移除（見下方）再重跑 `setup.ps1`。 |

## 移除

plugin：

```powershell
claude plugin uninstall ieee80211-spec@ieee80211-spec-tools
claude plugin marketplace remove ieee80211-spec-tools
```

解除安裝會一併刪除本機索引複本。最後刪除解壓資料夾，以及 `%USERPROFILE%\.claude\plugins\cache\ieee80211-spec-tools`：
Claude Code 每次安裝或更新都會在這裡留一份約 47 MB 的複本，解除安裝時不會刪。

exe 版 / Python 版：

```powershell
claude mcp remove --scope user ieee80211-spec
```

Codex：刪掉 `%USERPROFILE%\.codex\config.toml` 裡的 `[mcp_servers.ieee80211-spec]` 與 `[mcp_servers.ieee80211-spec.env]` 兩段（setup.ps1 修改前已在同資料夾留備份）。
最後刪除解壓資料夾與 `%LOCALAPPDATA%\ieee80211-spec-data`。
