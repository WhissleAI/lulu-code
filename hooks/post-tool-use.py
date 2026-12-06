#!/usr/bin/env python3
"""PostToolUse: tool calls are evidence for the checklist (edits, test runs), touched files go to the ledger, and the
director's stream sees the tool result. Silent, except when a failed command names a key Lulu holds but .env lacks."""
from _run import run


def main(data):
    from lulu_arc.engine import on_post_tool
    out = on_post_tool(data)
    if out.get("context"):
        import json
        import sys
        json.dump({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": out["context"]}},
                  sys.stdout)


run(main)
