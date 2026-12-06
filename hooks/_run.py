"""Shared runner for the Claude Code hooks: put the repo on sys.path, read the hook JSON, call lulu_arc.engine, and
never let an exception reach stdout (a hook that crashes must not block the user)."""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def read() -> dict:
    try:
        return json.load(sys.stdin)
    except Exception:  # noqa: BLE001
        return {}


def run(fn):
    try:
        fn(read())
    except Exception as e:  # noqa: BLE001 - fail open, say why on stderr only (shown in `claude --debug hooks`)
        print(f"lulu hook: {e.__class__.__name__}: {e}", file=sys.stderr)
    sys.exit(0)
