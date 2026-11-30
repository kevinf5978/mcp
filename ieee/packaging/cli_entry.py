"""PyInstaller entry point for ieee80211-spec.exe (the command line: import PDFs, query)."""
import sys

from ieee80211_spec.cli import main

if __name__ == "__main__":
    sys.exit(main())
