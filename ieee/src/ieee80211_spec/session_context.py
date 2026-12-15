"""Fixed hint that the Claude Code plugin's SessionStart hook adds to every session's context.

It lets a question about the standard reach the skill and tools without the user naming the plugin. It is a
preference only: it grants no permission and other questions are unaffected. Kept apart from server.py so the
packaged exe can print it without importing the MCP library (packaging/server_entry.py), as the hook runs at every
session start.
"""
from __future__ import annotations

import json

SESSION_CONTEXT = (
    "The ieee80211-spec plugin is installed: a local index of the original text of IEEE 802.11 (Wi-Fi) standards. "
    "When the user asks what an IEEE 802.11 standard defines or requires (clauses, tables, frame formats, timing, "
    "MCS and rates, test conditions or limits such as EVM, spectral mask or receiver sensitivity), also in Chinese "
    "or shorthand and without naming the plugin, use the ieee80211-spec skill and its tools first and answer from "
    "the standard text, not from memory or a web search. This does not apply to other questions."
)


def hook_output() -> str:
    """Return the SessionStart hook output that adds SESSION_CONTEXT to the session.

    Returns:
        One line of JSON in Claude Code's SessionStart hook format (hookSpecificOutput.additionalContext).
    """
    return json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": SESSION_CONTEXT}})
