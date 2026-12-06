#!/usr/bin/env python3
"""Stop: verify the turn's checklist. Asks with no evidence -> block once with the list (never when
stop_hook_active, never twice per turn; LULU_VERIFY=block|note|off). Also labels the turn for the director."""
import json
import sys

from _run import run


def main(data):
    from lulu_arc.engine import on_stop
    out = on_stop(data)
    if out.get("block"):
        json.dump({"decision": "block", "reason": out["block"]}, sys.stdout)


run(main)
