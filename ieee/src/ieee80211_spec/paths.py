"""Where the index lives: the data folder from --data-dir or the IEEE80211_SPEC_DATA environment variable.

Kept apart from cli.py so the MCP server does not load the PDF reader.
"""
from __future__ import annotations

import os
from pathlib import Path

from ieee80211_spec.store import SpecError

DATA_DIR_ENV = "IEEE80211_SPEC_DATA"
INDEX_FILE = Path("index") / "ieee80211_spec.sqlite"


def resolve_data_dir(data_dir: str | None) -> Path:
    """Return the data folder from --data-dir or the environment.

    Args:
        data_dir: Value of --data-dir, or None.

    Returns:
        Absolute path of the data folder.

    Raises:
        SpecError: When neither --data-dir nor the environment variable is set.
    """
    folder = data_dir or os.environ.get(DATA_DIR_ENV)
    if not folder:
        raise SpecError(
            f"No data folder. Pass --data-dir <folder> or set the {DATA_DIR_ENV} environment variable "
            "to a folder outside any git repository."
        )
    return Path(folder).expanduser().resolve()


def resolve_index_path(data_dir: str | None) -> Path:
    """Return the index file path inside the data folder.

    Args:
        data_dir: Value of --data-dir, or None.

    Returns:
        Absolute path of the index file.

    Raises:
        SpecError: When neither --data-dir nor the environment variable is set.
    """
    return resolve_data_dir(data_dir) / INDEX_FILE
