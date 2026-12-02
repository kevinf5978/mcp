# IEEE 802.11 標準查詢工具：快速上手

讓 Claude Code、Codex、Cursor 或 Antigravity 直接查 IEEE 802.11-2024 與 802.11be-2024 的原文：條款、表格、搜尋，
每個答案都附標準、條款 / 表號和 PDF 頁碼。工具在你自己的電腦上執行，不需要連到任何內部伺服器。

## 使用前

- IEEE 標準受版權保護，公司授權只限內部人員依授權用途使用。不要把索引檔、查到的原文或這個工具轉給公司以外的人；
  檔名結尾是 `-index.zip` 的安裝包本身就含索引（IEEE 原文），同樣只能留在公司內部。
- 查詢結果會送到你使用的 AI 服務（Claude / Codex / Cursor / Antigravity）。請使用公司核准的帳號。

## 需要

- Windows 64 位元。
- Claude Code、Codex、Cursor 或 Antigravity CLI（至少一個）。
- 安裝包（向工具負責人索取），都不用裝 Python。建議用你的 AI 工具對應的 plugin：

  | 安裝包 | 給誰用 | 共用索引路徑 |
  | --- | --- | --- |
  | `ieee80211-spec-<日期>-<版本>-plugin.zip` | Claude Code（2.1.332 測過） | 安裝時自己輸入（向負責人索取） |
  | `ieee80211-spec-<日期>-<版本>-codex.zip` | Codex CLI / Codex 桌面版（CLI 0.172.0 測過） | 已內建 |
  | `ieee80211-spec-<日期>-<版本>-cursor.zip` | Cursor（cursor-agent 2026.11.22、2026.12.01 測過；IDE 待確認） | 已內建 |
  | `ieee80211-spec-<日期>-<版本>-antigravity.zip` | Antigravity CLI（agy 1.5.20、1.5.21 測過） | 已內建 |

  每種 plugin 都另有**索引已內建**的版本，檔名結尾多 `-index`（例如 `...-plugin-index.zip`、`...-codex-index.zip`）：
  索引就在 plugin 裡，不需要共用資料夾、不用連 VPN；逐步安裝見同一個 zip 裡的 `INSTALL_SOP_zh.md`（含安裝前檢查與完成檢查表），
  索引更新時負責人會給新的 zip。

  另有 **exe 版** `...-exe.zip` 與 **Python 版** `....zip`，用 `setup.ps1` 一次設定 Claude Code 與 Codex（見後面）；
  Python 版需要 Python 3.12（64 位元，從公司軟體中心或 python.org 安裝，勾選「py launcher」）。
- 同一個 AI 工具只用一種。改用 plugin 前，若已用 `setup.ps1` 設定過 Claude Code，先執行
  `claude mcp remove --scope user ieee80211-spec`，否則同一組工具會出現兩次。

## 安裝 Claude Code plugin

1. 把 zip 解壓到自己電腦上的固定位置，例如 `C:\Tools\ieee80211-spec-plugin`（路徑不要超過約 100 個字元）。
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

**索引已內建的版本（`...-plugin-index.zip`）**：不需要共用資料夾，也不用連 VPN。步驟同上，但第二行不加 `--config`：

```powershell
claude plugin marketplace add "C:\Tools\ieee80211-spec-plugin"
claude plugin install ieee80211-spec@ieee80211-spec-tools
```

重新開啟 Claude Code 後就能查。索引更新時負責人會給新的 zip（見「更新」）。已經裝了需要共用路徑的版本，要改用這個版本時，
先照「移除」把它移除，再解壓到新的空資料夾安裝。

## 安裝 Codex、Cursor、Antigravity plugin

這三個 plugin 已內建共用索引路徑，不用輸入。每次啟動時，plugin 在背景檢查共用索引，有變動才複製到本機
`%LOCALAPPDATA%\ieee80211-spec-sync`（約 47 MB，先確認複本完整可用才換上）。三個 AI 工具共用這一份，同時啟動也不會互相覆蓋。
第一次啟動、還在複製時，agent 會說索引還沒好、請稍後再問（通常幾秒）；共用資料夾連不到時（例如沒連 VPN），
照常使用之前複製的索引，答案最後會附一行說明。

索引已內建的版本（`...-codex-index.zip`、`...-cursor-index.zip`、`...-antigravity-index.zip`）直接讀 plugin 裡的索引，
不複製、不需要共用資料夾，安裝步驟和下面相同。要從需要共用路徑的版本改用它，先照「移除」把舊的移除再安裝。

先把 zip 解壓到自己電腦上的固定位置（不要放網路磁碟，路徑不要超過約 100 個字元），再依工具執行：

- **Codex**（CLI 與桌面版共用）：

  ```powershell
  codex plugin marketplace add "C:\Tools\ieee80211-spec-codex"
  codex plugin add ieee80211-spec@ieee80211-spec-codex
  ```

  若已用 `setup.ps1` 設定過 Codex，先刪掉 `%USERPROFILE%\.codex\config.toml` 裡的 `[mcp_servers.ieee80211-spec]` 與
  `[mcp_servers.ieee80211-spec.env]` 兩段，否則同一組工具會出現兩次。
- **Cursor**：把解壓出的 `ieee80211-spec` 資料夾整個複製到 `%USERPROFILE%\.cursor\plugins\local\`，再重新開啟 Cursor。
  公司若關閉了本機 plugin，Cursor 不會載入，請洽 IT。
- **Antigravity CLI**：

  ```powershell
  agy plugin install "C:\Tools\ieee80211-spec-antigravity\ieee80211-spec"
  ```

  agy 呼叫 MCP 工具前會請你確認（headless 的 `agy -p` 無法詢問，會直接拒絕），選允許即可。

重新開啟 AI 工具後，問一句「呼叫 list_specs」，回答列出兩本標準即可使用。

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

- **plugin**：共用索引更新後，下次開 AI 工具會自動複製，不用做任何事。發新版 zip 時，先關掉該 AI 工具的所有視窗：
  - Claude Code：解壓覆蓋到同一個資料夾，執行 `claude plugin update ieee80211-spec@ieee80211-spec-tools`。
  - Codex：解壓覆蓋到同一個資料夾，再執行一次 `codex plugin add ieee80211-spec@ieee80211-spec-codex`（會換成新版並刪掉舊版）。
  - Cursor：刪除 `%USERPROFILE%\.cursor\plugins\local\ieee80211-spec`，再把新的 `ieee80211-spec` 資料夾複製進去。
  - Antigravity CLI：對新解壓的資料夾再執行一次 `agy plugin install "...\ieee80211-spec"`（會取代舊版）。

  最後重新開啟 AI 工具。索引已內建的版本（`...-index.zip`）不會自動更新索引：負責人更新索引時會給新的 zip，照上面的方式更新。
- **exe 版 / Python 版**：負責人更新共用索引或發新版 zip 時，關掉 Claude Code / Codex，重新執行同一行 `setup.ps1`。
  索引沒變就不會重複複製；client 設定已存在就不會重複加。

## 常見問題

| 狀況 | 處理 |
| --- | --- |
| `Python 3.12 is not installed` | 改用 exe 版；或安裝 Python 3.12（64 位元），含 py launcher。 |
| server 啟動失敗，log 有 `DLL load failed ... The filename or extension is too long` | 解壓資料夾的路徑太長（程式裡的檔案路徑超過 Windows 的 260 字元上限）。移除後解壓到較短的路徑，例如 `C:\Tools\ieee80211-spec-plugin`，再安裝。 |
| exe 被防毒擋下或刪除 | 聯絡 IT 把解壓資料夾加入允許清單，或向負責人索取已簽章的版本。 |
| 第一次問問題等很久 | 剛解壓的 exe 第一次啟動會被防毒掃描（約 10–20 秒），之後約 1–2 秒。 |
| `Cannot replace ... it is in use` | 關掉 Claude Code / Codex 後重跑。 |
| plugin 顯示 `Cannot read ...\ieee80211_spec.sqlite` | 本機還沒有索引，而共用資料夾連不到：確認 VPN 與權限。Claude Code plugin 也可能是路徑打錯，用 `/plugin` 的 Configure options 改路徑，再開新的 session；其他 plugin 的路徑是內建的，路徑錯了請找負責人。 |
| plugin 顯示 `... could not be replaced ...` 或 `... replaced while it was being copied ...` | 另一個 AI 工具正在讀索引，或負責人剛好在更新共用索引。這次沿用舊索引，下次啟動會再更新。 |
| plugin 顯示 `... cannot be used (...): it is damaged or was built by another version` | 共用索引不能用（損壞、不完整或版本不符），請通知負責人。已經複製過索引的人照常用舊索引；第一次安裝的人要等負責人修好。 |
| agent 說索引正在複製、請稍後再問（`is being copied` / `Another session was copying`） | 第一次啟動或共用索引剛更新，正在背景複製（通常幾秒）。稍後再問同一個問題即可，不用重開；過了一兩分鐘還是這樣（例如另一個 AI 工具的複製中途被關掉），重新開啟 AI 工具。 |
| 答案最後附一行 `Index update note for the user ...` | 這次啟動時索引更新沒有完成或沒能確認（例如沒連 VPN，就用之前複製的索引），那一行寫了原因；照它的說明處理後重開 AI 工具。 |
| `... was copied from <路徑 A>, not from <路徑 B> ...` 或 `... has no record of the shared folder it was copied from ...` | 這台電腦上另一個 AI 工具的 plugin 用的可能是另一個共用路徑（通常是舊版安裝包）。先把各工具都更新成同一版；確定要換路徑時，照訊息關掉所有 AI 工具、刪除訊息裡的資料夾，再重開。 |
| `The local IEEE 802.11 index ... cannot be used (...)` | 本機的索引複本壞了或不完整。關掉所有 AI 工具、刪除 `%LOCALAPPDATA%\ieee80211-spec-sync`，再重開（會重新複製）。 |
| `No ieee80211_spec.sqlite in ...` | 共用路徑打錯，或沒有該資料夾的權限。 |
| agent 說沒有這個工具 | 重開 AI 工具，或在新的 session 再問一次（Codex 實測偶爾會漏找 plugin 的工具）。用 `setup.ps1` 設定的 Claude Code 可用 `claude mcp get ieee80211-spec` 檢查設定。 |
| Cursor 顯示 `ieee80211-spec` server 啟動失敗（`--data-dir is ${CLAUDE_PLUGIN_DATA}`） | Cursor 會一併載入 Claude Code 已安裝的 plugin；需要共用路徑的 Claude Code plugin（`...-plugin.zip`）在 Cursor 裡不能用，所以啟動時就自行結束。Cursor 用的是 `ieee80211-spec-plugin` 這組工具，不影響使用。 |
| Cursor 裡有兩組 IEEE 工具（`ieee80211-spec` 與 `ieee80211-spec-plugin`） | 同一台電腦裝了索引已內建的 Claude Code plugin（`...-plugin-index.zip`）時，Cursor 也可能載入它，兩組都能查，但各用自己 plugin 裡的索引，版本可能不同。請向負責人確認兩個 zip 含同一份索引，索引更新時兩個一起更新；兩組 `list_specs` 結果相同只能初步核對，不保證索引完全相同。 |
| AI 工具顯示 server 啟動失敗（`--bundled-index: there is no index at ...`） | 索引已內建的 plugin 裡少了索引（例如被防毒移走、解壓不完整）。重新解壓同一個 zip 覆蓋；Codex、Antigravity 再執行一次安裝指令（它們用安裝時複製的那份）；再重開 AI 工具。 |
| 已經設定過但路徑錯了 | 先移除（見下方）再重跑 `setup.ps1`。 |

## 移除

Claude Code plugin：

```powershell
claude plugin uninstall ieee80211-spec@ieee80211-spec-tools
claude plugin marketplace remove ieee80211-spec-tools
```

解除安裝會一併刪除本機索引複本。最後刪除解壓資料夾，以及 `%USERPROFILE%\.claude\plugins\cache\ieee80211-spec-tools`：
Claude Code 每次安裝或更新都會在這裡留一份約 47 MB（索引已內建的版本約 96 MB）的複本，解除安裝時不會刪。

Codex、Cursor、Antigravity plugin（先關掉該 AI 工具）：

- Codex：

  ```powershell
  codex plugin remove ieee80211-spec@ieee80211-spec-codex
  codex plugin marketplace remove ieee80211-spec-codex
  ```

  會留下空資料夾 `%USERPROFILE%\.codex\plugins\cache\ieee80211-spec-codex`，可以刪除。
- Cursor：刪除 `%USERPROFILE%\.cursor\plugins\local\ieee80211-spec`。
- Antigravity CLI：執行 `agy plugin uninstall ieee80211-spec`。會留下工具說明的快取
  `%USERPROFILE%\.gemini\antigravity-cli\mcp\ieee80211-spec_ieee80211-spec-plugin` 與空資料夾
  `%USERPROFILE%\.gemini\antigravity-cli\plugin_data\ieee80211-spec`，可以刪除。

三個都移除後，再刪除解壓資料夾與本機索引複本 `%LOCALAPPDATA%\ieee80211-spec-sync`（三個 AI 工具共用這一份）。

exe 版 / Python 版：

```powershell
claude mcp remove --scope user ieee80211-spec
```

Codex：刪掉 `%USERPROFILE%\.codex\config.toml` 裡的 `[mcp_servers.ieee80211-spec]` 與 `[mcp_servers.ieee80211-spec.env]` 兩段（setup.ps1 修改前已在同資料夾留備份）。
最後刪除解壓資料夾與 `%LOCALAPPDATA%\ieee80211-spec-data`。
