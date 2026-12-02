# IEEE 802.11 標準查詢工具：安裝 SOP（索引已內建版）

適用於負責人給你的 `ieee80211-spec-<日期>-<版本>-<工具>-index.zip`：索引已在安裝包裡，不需要共用資料夾，也不用連 VPN。
其他版本（需要共用資料夾的 plugin、exe 版、Python 版），以及更新、移除、常見問題，請看同一個 zip 裡的 `QUICKSTART_zh.md`。

照順序做完第 1～5 步，最後對照「完成檢查表」。

## 1. 安裝前確認

- **電腦**：Windows 64 位元。
- **AI 工具**：已安裝並登入下列其中一個（括號內是測過的版本）：
  Claude Code（2.1.332）、Codex CLI / 桌面版（CLI 0.172.0）、Cursor（cursor-agent 2026.11.22、2026.12.01；IDE 待確認）、
  Antigravity CLI（agy 1.5.20、1.5.21）。
- **授權**：zip 裡的索引是 IEEE 原文，只能留在公司內部，不要上傳或轉寄給公司以外的人。查詢結果會送到你使用的 AI 服務，
  請用公司核准的帳號。
- **安裝包和 AI 工具要對應**：

  | zip 檔名結尾 | AI 工具 | 建議解壓到 |
  | --- | --- | --- |
  | `-plugin-index.zip` | Claude Code | `C:\Tools\ieee80211-spec-plugin` |
  | `-codex-index.zip` | Codex | `C:\Tools\ieee80211-spec-codex` |
  | `-cursor-index.zip` | Cursor | `C:\Tools\ieee80211-spec-cursor` |
  | `-antigravity-index.zip` | Antigravity CLI | `C:\Tools\ieee80211-spec-antigravity` |

- **舊版要先移除**：同一個 AI 工具已裝過這個工具時，先照 `QUICKSTART_zh.md` 的「移除」移除，否則工具會出現兩組或用到舊設定。
  檢查方式：

  | AI 工具 | 表示已裝過 |
  | --- | --- |
  | Claude Code | `claude plugin list` 有 `ieee80211-spec@ieee80211-spec-tools`，或 `claude mcp get ieee80211-spec` 找得到設定 |
  | Codex | `codex plugin marketplace list` 有 `ieee80211-spec-codex`，或 `%USERPROFILE%\.codex\config.toml` 有 `[mcp_servers.ieee80211-spec]` |
  | Cursor | `%USERPROFILE%\.cursor\plugins\local\ieee80211-spec` 資料夾存在 |
  | Antigravity CLI | `agy plugin list` 有 `ieee80211-spec` |

  已經裝過索引已內建版、只是要換新的 zip：這是更新，照 `QUICKSTART_zh.md` 的「更新」做。

## 2. 解壓

1. 先關掉要安裝的 AI 工具（所有視窗）。
2. 把 zip 解壓到上表建議的資料夾（新的空資料夾）。在 PowerShell 執行（換成你的 zip 路徑與對應的資料夾）：

   ```powershell
   Expand-Archive "$env:USERPROFILE\Downloads\ieee80211-spec-<日期>-<版本>-plugin-index.zip" "C:\Tools\ieee80211-spec-plugin"
   ```

   用檔案總管「解壓縮全部」也可以，但要把目的地改成上表的資料夾（預設會多一層以 zip 檔名命名的資料夾，路徑也比較長）。

3. 注意：
   - 放在自己電腦的磁碟，不要放網路磁碟。
   - 資料夾路徑不要超過約 100 個字元：太深的話程式會出現 `DLL load failed ... The filename or extension is too long`。
   - 安裝後保留這個資料夾：Claude Code 每次都從這裡執行，其他工具更新時也會用到。

## 3. 檢查解壓出的程式

在 PowerShell 執行對應的那一行（換成你的解壓資料夾）：

| AI 工具 | 指令 |
| --- | --- |
| Claude Code | `& "C:\Tools\ieee80211-spec-plugin\plugins\ieee80211-spec\ieee80211-spec-mcp\ieee80211-spec-mcp.exe" --bundled-index --check` |
| Codex | `& "C:\Tools\ieee80211-spec-codex\plugins\ieee80211-spec\ieee80211-spec-mcp\ieee80211-spec-mcp.exe" --bundled-index --check` |
| Cursor | `& "C:\Tools\ieee80211-spec-cursor\ieee80211-spec\ieee80211-spec-mcp\ieee80211-spec-mcp.exe" --bundled-index --check` |
| Antigravity CLI | `& "C:\Tools\ieee80211-spec-antigravity\ieee80211-spec\ieee80211-spec-mcp\ieee80211-spec-mcp.exe" --bundled-index --check` |

正確時列出兩行標準（頁數等數字依索引版本而定）：

```text
IEEE Std 802.11-2024: 5956 pages, 6652 clauses, 1553 tables, ...
IEEE Std 802.11be-2024: 1020 pages, 1193 clauses, 289 tables, ...
```

第一次執行會被防毒掃描，可能要 10～20 秒。出現錯誤就先不要往下做，看最後的「安裝時常見狀況」。

## 4. 安裝到 AI 工具

**Claude Code**：

```powershell
claude plugin marketplace add "C:\Tools\ieee80211-spec-plugin"
claude plugin install ieee80211-spec@ieee80211-spec-tools
```

不用加 `--config`（索引已內建）。執行 `claude plugin list`，應看到 `ieee80211-spec@ieee80211-spec-tools`、Status 為 enabled。

**Codex**（CLI 與桌面版共用）：

```powershell
codex plugin marketplace add "C:\Tools\ieee80211-spec-codex"
codex plugin add ieee80211-spec@ieee80211-spec-codex
```

**Cursor**：把解壓出的 `ieee80211-spec` 資料夾整個複製到 `%USERPROFILE%\.cursor\plugins\local\`：

```powershell
New-Item -ItemType Directory -Force "$env:USERPROFILE\.cursor\plugins\local" | Out-Null
Copy-Item "C:\Tools\ieee80211-spec-cursor\ieee80211-spec" "$env:USERPROFILE\.cursor\plugins\local\" -Recurse
```

公司若關閉了本機 plugin，Cursor 不會載入，請洽 IT。

**Antigravity CLI**：

```powershell
agy plugin install "C:\Tools\ieee80211-spec-antigravity\ieee80211-spec"
```

## 5. 重開 AI 工具並確認可用

1. 重新開啟 AI 工具，開一個新的對話（session）。
2. 輸入「呼叫 list_specs」。回答列出 IEEE Std 802.11-2024 與 IEEE Std 802.11be-2024 兩本標準，就安裝完成。
   - Antigravity CLI 呼叫工具前會請你確認，選允許。
   - Codex 偶爾會說找不到這個工具：開新的 session 再問一次。
3. 開始使用：直接用中文問，例如「11ax 2.4G 40M 的發射遮罩是多少？」。怎麼問、看答案要注意什麼，見 `QUICKSTART_zh.md`。

## 完成檢查表

- [ ] zip 和 AI 工具對應；解壓在本機磁碟，路徑不超過約 100 個字元
- [ ] 同一個 AI 工具的舊版已移除
- [ ] 第 3 步的檢查列出兩本標準
- [ ] 第 4 步的安裝指令沒有錯誤訊息
- [ ] 重開後「呼叫 list_specs」列出兩本標準

## 安裝時常見狀況

| 狀況 | 處理 |
| --- | --- |
| `DLL load failed ... The filename or extension is too long` | 解壓路徑太深。照第 2 步解壓到較短的路徑（例如 `C:\Tools\...`），重做第 3、4 步。 |
| `--bundled-index: there is no index at ...` | 解壓不完整，或索引被防毒移走。重新解壓同一個 zip；Codex、Antigravity 再執行一次第 4 步的安裝指令。仍然一樣請洽 IT 或工具負責人。 |
| 第 3 步超過 1 分鐘沒有反應，或被防毒擋下 | 程式沒有數位簽章，公司防毒可能攔截。請 IT 放行解壓資料夾裡的 `ieee80211-spec-mcp.exe`。 |
| AI 工具裡出現兩組 IEEE 工具 | 舊版沒移除，照第 1 步檢查並移除舊版。Cursor 另有一種情況見 `QUICKSTART_zh.md` 的常見問題。 |

其他問題見 `QUICKSTART_zh.md` 的「常見問題」；仍無法解決時，把錯誤訊息截圖給工具負責人。
