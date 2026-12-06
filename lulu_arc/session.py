"""Per-session state, and the outcome labels the director learns from.

State (~/.lulu/sessions/<id>.json): turn_index, last prompt time, the current turn (turn_id, act, by, needs, asks,
tool counters), the previous turn's counters (the next prompt's features), the checklist.

Outcomes are read from what the developer does NEXT - the cheapest honest label there is:

    the next prompt corrects the last turn ("no", "revert", "that's wrong")   prev reward -1; this turn label CORRECT
    "just do it" / "go ahead" right after a CLARIFY                           prev label DIRECT (the question was not needed)
    "plan first" / "make a plan" after a turn that went straight in           prev label PLAN_FIRST
    an explicit parallel request after a multi-file DIRECT turn               prev label PARALLELIZE
    a clean turn: every item done or verified, no tool errors, no correction  prev reward +1, label = its own act
    Stop found asks with no evidence                                          label needs.verify = 1
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time

from .paths import session_file

RE_GO = re.compile(r"^\s*(?:just\s+)?(?:do it|go ahead|go for it|proceed|you decide|your call|whatever you think|"
                   r"just (?:fix|do|make|implement) it|don'?t ask|stop asking|no need to ask)\b", re.I)
RE_PLAN = re.compile(r"\b(?:plan (?:it |this )?first|make a plan|write a plan|think (?:it )?through first|"
                     r"before (?:you )?(?:code|coding|editing|changing)|outline (?:the )?(?:steps|approach))\b", re.I)
RE_PAR = re.compile(r"\b(?:in parallel|parallel\w*|concurrently|simultaneously|subagents?|fan.?out|at the same time)\b",
                    re.I)


def load(session_id: str) -> dict:
    p = session_file(session_id)
    try:
        return json.loads(p.read_text())
    except Exception:  # noqa: BLE001
        return {"session_id": session_id, "turn_index": -1, "checklist": [], "created": time.time()}


def save(state: dict) -> None:
    p = session_file(state.get("session_id", "default"))
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".s", suffix=".json")
    with os.fdopen(fd, "w") as f:
        json.dump(state, f)
    os.replace(tmp, p)


def features_state(state: dict, now: float) -> dict:
    """The session-level numbers prompt_event reads."""
    cur = state.get("turn") or {}
    from .checklist import counts
    o, v = counts(state)
    last = state.get("last_prompt_t")
    return {"turn_index": max(0, state.get("turn_index", -1) + 1), "secs_since_prev": (now - last) if last else 0,
            "prev_tool_calls": cur.get("tools", 0), "prev_tool_errors": cur.get("errors", 0),
            "prev_files_edited": len(cur.get("files", [])), "prev_subagents": cur.get("subagents", 0),
            "prev_act": cur.get("act"), "open_items": o, "verified_items": v}


def label_previous(state: dict, text: str, sig, situation: str) -> list[tuple[str, dict, float | None, str]]:
    """Outcomes for the previous turn (and this one) from the new prompt: [(turn_id, label, reward, source)]."""
    prev = state.get("turn") or {}
    pid = prev.get("turn_id")
    if not pid:
        return []
    out = []
    act = prev.get("act")
    corrected = situation == "correction" and sig.flags.get("correction")
    if corrected:
        out.append((pid, {}, -1.0, "next_correction"))
    if act == "CLARIFY" and RE_GO.search(text):
        out.append((pid, {"act": "DIRECT"}, -0.5, "clarify_unneeded"))
    elif RE_PLAN.search(text) and act in ("DIRECT", "PARALLELIZE", "CONTINUE"):
        out.append((pid, {"act": "PLAN_FIRST"}, -0.5, "asked_plan"))
    elif RE_PAR.search(text) and act == "DIRECT" and (len(prev.get("files", [])) >= 2 or prev.get("n_asks", 0) >= 2):
        out.append((pid, {"act": "PARALLELIZE"}, -0.5, "asked_parallel"))
    elif not corrected:
        items = [i for i in state.get("checklist", []) if i.get("turn") == prev.get("index")]
        clean = not prev.get("errors") and all(i["status"] in ("done", "verified", "dropped") for i in items)
        if clean and act and (items or prev.get("tools")):
            out.append((pid, {"act": act}, 1.0, "clean_turn"))
    return out
