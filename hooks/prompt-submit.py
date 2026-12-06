#!/usr/bin/env python3
"""UserPromptSubmit: Arc reads the prompt (intent, entities, asks), the director picks how to approach it, and one
compact context block goes to the agent: the act + directive, the checklist, related entities, project notes, code
pointers. Also keeps the Lulu MCP routing for non-coding questions (gated so coding prompts are never misrouted)."""
import json

from _run import run


def main(data):
    from lulu_arc.engine import on_prompt
    out = on_prompt(data, client="claude-code")
    if out.get("context"):
        json.dump({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                          "additionalContext": out["context"]}}, __import__("sys").stdout)


run(main)
