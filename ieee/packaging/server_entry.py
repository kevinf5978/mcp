"""PyInstaller entry point for ieee80211-spec-mcp.exe (the MCP server)."""
import sys

if sys.argv[1:] == ["--session-context"]:
    # The plugin's SessionStart hook runs this at every session start: answer without importing the MCP library
    # (about 1.3 s of the exe's start-up). server.main handles the same option.
    from ieee80211_spec.session_context import hook_output

    print(hook_output())
    sys.exit(0)

from ieee80211_spec.server import main  # pylint: disable=wrong-import-position

if __name__ == "__main__":
    sys.exit(main())
