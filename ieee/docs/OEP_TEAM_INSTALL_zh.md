# OEP、Claude Code 與 Cursor 團隊版安裝 SOP｜IEEE 802.11 標準查詢

適用於 Windows 64 位元上的 OEP 1.0.57、Claude Code CLI 與 Cursor。OEP 與 Claude Code 安裝包檔名含 `20261215-8d7682f`，外掛版本分別為 `0.20261215.140037` 與 `0.20261215.135924`；Cursor 安裝包檔名含 `20261215-bba974f`，外掛版本為 `0.20261215.155826`。

## 1. 準備安裝檔與索引

向團隊負責人取得索引檔及所用工具對應的 ZIP。使用多種工具時，索引只需放置一次。IEEE 索引僅供具相應授權的同事使用。

| 檔案 | 用途 |
| --- | --- |
| `ieee80211-spec-20261215-8d7682f-oep.zip` | 在 OEP 介面直接選取此 ZIP，保留壓縮格式。 |
| `ieee80211-spec-20261215-8d7682f-claude-team.zip` | 解壓到固定資料夾，再由 Claude Code 加入本機 marketplace。 |
| `ieee80211-spec-20261215-bba974f-cursor.zip` | 解壓後將外掛資料夾放入 Cursor 的本機外掛目錄。 |
| `ieee80211_spec.sqlite` | 放到電腦上的固定位置，供外掛查詢。 |

## 2. 放置索引

用檔案總管建立 `C:\IEEE80211\index`，將 SQLite 檔複製進去。完成後，完整檔案路徑應為：

```text
C:\IEEE80211\index\ieee80211_spec.sqlite
```

如果這台電腦的 Claude Code 團隊版已使用同一路徑，可以直接沿用。可在 PowerShell 執行以下指令，結果應為 `True`：

```powershell
Test-Path -LiteralPath 'C:\IEEE80211\index\ieee80211_spec.sqlite' -PathType Leaf
```

## 3. 在 OEP 安裝

1. 開啟 OEP，依序點選 **能力 → 外掛 → 安裝外掛**。
2. 選取第 1 步的 `-oep.zip`。在預覽中核對外掛名稱 `ieee80211-spec`、版本 `0.20261215.140037`，以及 MCP 啟動參數 `--data-dir C:\IEEE80211`。
3. **若預覽顯示「找不到程式」**，先核對上一步資訊。OEP 1.0.57 會在檔案寫入前檢查預定的 EXE 路徑，因此這時可能出現紅色標籤。資訊相符即可確認安裝。
4. 安裝完成後，到要使用的智能體設定中啟用 `ieee80211-spec` 外掛，再開啟該智能體的對話。

## 4. 在 Claude Code 安裝或更新

先完成第 2 節。以下指令在 Windows PowerShell 執行。輸入 `claude --version` 應顯示版本號碼。若已安裝過此外掛，直接看「更新既有版本」。

### 首次安裝

1. 將 `ieee80211-spec-20261215-8d7682f-claude-team.zip` 存入或複製到 Windows 的「下載」資料夾，用檔案總管在該資料夾空白處按右鍵，選擇「在終端機中開啟」。在 PowerShell 解壓並驗證 marketplace：

   ```powershell
   $market = Join-Path $env:LOCALAPPDATA 'ieee80211-spec-plugin-index'
   Expand-Archive -LiteralPath '.\ieee80211-spec-20261215-8d7682f-claude-team.zip' -DestinationPath $market
   claude plugin validate "$market"
   ```

2. 看到 `Validation passed` 後，在同一個 PowerShell 視窗執行：

   ```powershell
   claude plugin marketplace add "$market" --scope user
   claude plugin install ieee80211-spec@ieee80211-spec-tools --scope user
   ```

3. 保留解壓後的 marketplace 資料夾，供 Claude Code 後續載入與更新。重新啟動 Claude Code，依下方「確認安裝結果」檢查。

### 更新既有版本

1. 在 PowerShell 執行 `claude plugin marketplace list --json`，找到名稱為 `ieee80211-spec-tools`、來源為 `directory` 的項目，記下其 `path`。這是目前登記的 marketplace 路徑。
2. 關閉使用中的 Claude Code 工作階段。將新版 `-claude-team.zip` 解壓到一個新的暫存資料夾，對解壓後含有 `.claude-plugin\marketplace.json` 的資料夾執行 `claude plugin validate "解壓後的完整路徑"`。
3. 驗證通過後，將舊 marketplace 內的 `plugins\ieee80211-spec` 資料夾移到備份位置。把新版的 `plugins\ieee80211-spec` 整個複製到原位置，並將新版的 `.claude-plugin\marketplace.json` 複製到舊 marketplace 的同一相對位置。
4. 執行更新，然後重新啟動 Claude Code：

   ```powershell
   claude plugin update ieee80211-spec@ieee80211-spec-tools --scope user
   ```

### 確認安裝結果

```powershell
claude plugin list --json | ConvertFrom-Json |
    Where-Object id -eq 'ieee80211-spec@ieee80211-spec-tools' |
    Select-Object id, version, scope, enabled
```

本版預期為 `version = 0.20261215.135924`、`scope = user`、`enabled = True`。在新開的 Claude Code 對話中完成第 6 節的查詢。

安裝啟用後不必修改個人 `CLAUDE.md` 或設定，也不必在問題中點名外掛：此版外掛在每個新對話開始時加入一段固定提示，詢問 IEEE 802.11 標準條文、表格、限值等問題時，Claude 會優先使用本外掛查原文；其他問題不受影響。這段提示不讀取對話內容、不更改權限，第一次呼叫外掛工具時仍依各自的權限設定詢問。

## 5. 在 Cursor 安裝或更新

1. 先完成第 2 節。Cursor 版會在 MCP 啟動時從 `C:\IEEE80211\index` 同步索引到本機快取。之後若替換索引，請重新啟動 Cursor，讓 MCP 重新同步。
2. 關閉 Cursor，將 `ieee80211-spec-20261215-bba974f-cursor.zip` 解壓到暫存資料夾。打開解壓結果，找到內含 `.cursor-plugin`、`mcp.json`、`rules` 與 `skills` 的 `ieee80211-spec` 資料夾。
3. 在檔案總管的位址列輸入 `%USERPROFILE%\.cursor\plugins\local`。若資料夾尚未建立，請先建立。若已安裝舊版，先把現有的 `ieee80211-spec` 移到此外掛目錄以外備份，再將第 2 步的整個 `ieee80211-spec` 資料夾複製進來。
4. 用 PowerShell 檢查安裝位置。以下指令應顯示版本 `0.20261215.155826`；若找不到檔案，檢查是否多複製了一層解壓資料夾。

   ```powershell
   $plugin = Join-Path $env:USERPROFILE '.cursor\plugins\local\ieee80211-spec'
   (Get-Content -Raw -LiteralPath (Join-Path $plugin '.cursor-plugin\plugin.json') | ConvertFrom-Json).version
   ```

5. 重新開啟 Cursor，在新對話中依第 6 節測試。此版外掛附帶一律套用的規則 `rules\ieee80211-provider.mdc`：查詢 IEEE 802.11 條文、表格、限值時，Cursor 會優先使用 **`ieee80211-spec-plugin`** 這組 MCP 工具，問題中不必點名外掛或伺服器。若同時看到 Claude Code 的 `ieee80211-spec`，只有在 `ieee80211-spec-plugin` 無法使用時才會改用它；可從工具呼叫紀錄確認實際使用的伺服器。

## 6. 確認可以查詢（OEP、Claude Code 與 Cursor 通用）

在對話中輸入：

> 請使用 ieee80211-spec 外掛的 list_specs，列出這台電腦已安裝的 IEEE 標準。

確認有實際呼叫工具，且結果列出 **IEEE Std 802.11-2024** 與 **IEEE Std 802.11be-2024**。再輸入：

> 請用 search_spec 搜尋「EHT 320 EVM」，限定 11be，列出第一筆結果的條款編號與名稱。

此版團隊索引的第一筆應為 **36.3.20.4.4 Transmitter modulation accuracy (EVM) test**。兩項都成功即完成安裝。

Claude Code 與 Cursor 另可在新對話直接輸入「查詢EHT BW320 所有MCS的EVM規範」（不提外掛名稱），確認回答前有呼叫外掛的工具（Claude Code 為 `ieee80211-spec`，Cursor 為 `ieee80211-spec-plugin`），且回答引用 IEEE Std 802.11be-2024 的條款或表格。

## 常見狀況

| 狀況 | 處理方式 |
| --- | --- |
| 安裝預覽顯示版本 `0.20261211.154825` 或更早 | 這是前一版。返回選檔畫面，改選檔名含 `20261215-8d7682f` 的 OEP ZIP。 |
| 出現 `The plugin is larger than 64 MiB` | 重新選取第 1 步的 `-oep.zip`。OEP 限制 ZIP 和展開後的大小，索引應依第 2 步單獨放置。 |
| 已確認安裝，重新開啟外掛詳情後仍顯示「找不到程式」 | 查看「安裝後實際執行」列出的完整 EXE 路徑，用檔案總管確認該檔案存在。若缺檔，請將外掛版本、路徑與畫面截圖交給團隊負責人。 |
| OEP 對話中沒有外掛工具 | 確認目前對話使用的智能體已啟用此外掛，再開新對話重試。 |
| MCP 可以啟動，但查不到索引 | 重做第 2 步，核對資料夾層級、檔名與讀取權限。若檔案存在但工具回報索引錯誤，請把完整錯誤訊息交給團隊負責人。 |
