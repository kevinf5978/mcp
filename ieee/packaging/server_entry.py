"""PyInstaller entry point for ieee80211-spec-mcp.exe (the MCP server)."""
import sys

from ieee80211_spec.server import main

if __name__ == "__main__":
    sys.exit(main())
