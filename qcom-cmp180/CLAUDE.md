# CLAUDE.md — qcom-cmp180-mcp

給在這個 repo 工作的 Claude Code。設計：[docs/DESIGN_20261125.md](docs/DESIGN_20261125.md)。

## 規則
- 與 RS-WMT 脫鉤（DESIGN §2）：不 import，也不以 WMT 的程式或設定為依據；例外只限 DESIGN §2 列出的項目。
- 依據來源：Qualcomm 官方文件與範例、R&S CMP180 文件、使用者提供的 bench 資訊（DESIGN §16）。
- 新增第三方套件前先問使用者。版本固定在 `requirements.txt`（執行時，會打包）與 `requirements-dev.txt`（開發）。
- 帳密只放客戶本機的設定檔，不進版控、不寫進 log 或 tool 回傳。

## 環境
- venv：`.venv`，Python 3.12 32-bit（配合 x86 QMSL DLL）。
  建立：`py -3.12-32 -m venv .venv`，再 `.venv\Scripts\python.exe -m pip install -r requirements-dev.txt`。
- 開發時啟動：在 `qcom-cmp180/` 資料夾執行 `.venv\Scripts\python.exe -m qcom_cmp180_mcp --config <設定檔>`。
  設定檔範例：`examples/qcom-cmp180-mcp.toml`。
- log：`%LOCALAPPDATA%\qcom-cmp180-mcp\logs\server_YYYYMMDD.log`。
- SSH 主機金鑰：`%LOCALAPPDATA%\qcom-cmp180-mcp\known_hosts`（server 自己的檔，首次連線信任；DUT 重刷後刪掉該行）。

## 檢查（commit 前三項都要通過；在 `qcom-cmp180/` 資料夾執行，範圍是這個專案全部的程式與測試）
```
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe -m pylint qcom_cmp180_mcp tests
.venv\Scripts\python.exe -m mypy
```
