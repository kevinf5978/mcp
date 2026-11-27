# mcp

MCP servers for RF test work, one project per folder. Each project has its own Python environment,
dependencies, tests and documentation; work inside the project folder.

| Folder | Project | What it does | Python |
|---|---|---|---|
| [`ieee/`](ieee/README.md) | ieee80211-spec | Local, read-only retrieval of IEEE 802.11 standard text from PDFs you are licensed to use | 3.12, 64-bit |
| [`qcom-cmp180/`](qcom-cmp180/docs/DESIGN_20261125.md) | qcom-cmp180-mcp | Qualcomm DUT WLAN TX / RX through QMSL + QUTS, measured by an R&S CMP180 (stdio MCP server) | 3.12, 32-bit (x86 QMSL DLL) |

## Working on a project

- Create the virtual environment inside the project folder (`ieee/.venv`, `qcom-cmp180/.venv`); the steps are in
  `ieee/README.md` and `qcom-cmp180/CLAUDE.md`.
- Run that project's checks (pytest, pylint, mypy) from its folder before committing; the commands are in the
  same files.
- `ieee/`: nothing from the IEEE standards is stored in this repository (see "Licence and data handling" in
  `ieee/README.md`).
