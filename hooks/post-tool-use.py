#!/usr/bin/env python3
"""PostToolUse: tool calls are evidence for the checklist (edits, test runs), touched files go to the ledger, and the
director's stream sees the tool result. Silent: it adds no context."""
from _run import run


def main(data):
    from lulu_arc.engine import on_post_tool
    on_post_tool(data)


run(main)
