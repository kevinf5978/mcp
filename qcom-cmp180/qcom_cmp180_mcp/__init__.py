"""MCP server that controls a Qualcomm DUT (QMSL + QUTS) and an R&S CMP180 for WLAN TX / RX tests."""

import os
import tempfile
import warnings
from pathlib import Path

__version__ = "0.1.0"
SERVER_NAME = "qcom-cmp180-mcp"

# cryptography (used by paramiko for SSH) warns at import that 32-bit Python is slower; the server must be 32-bit
# for the x86 QMSL DLL, so the warning only confuses the customer reading the agent's MCP log.
warnings.filterwarnings("ignore", message="You are using cryptography on a 32-bit Python", category=UserWarning)


def data_dir() -> Path:
    """Return the folder where the server keeps its own files (logs, SSH known_hosts); it is not created here.

    Returns:
        Path: `%LOCALAPPDATA%\\qcom-cmp180-mcp`; the temp folder is used when the agent starts the server without
        LOCALAPPDATA.
    """
    return Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / SERVER_NAME
