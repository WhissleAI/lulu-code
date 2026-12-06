"""Hook I/O contracts: pipe Claude Code's hook JSON in, check what comes out. Server down (default) and up (live)."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HOOKS = Path(__file__).resolve().parents[1] / "hooks"


def run(name, data, env_extra=None):
    env = dict(os.environ, **(env_extra or {}))
    r = subprocess.run([sys.executable, str(HOOKS / name)], input=json.dumps(data), capture_output=True, text=True,
                       env=env, timeout=30)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def session_flow(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    base = {"session_id": "s-test", "cwd": str(repo)}
    out = run("session-start.py", {**base, "hook_event_name": "SessionStart", "source": "startup"})
    assert "Lulu·Arc" in out
    o = json.loads(run("prompt-submit.py", {**base, "hook_event_name": "UserPromptSubmit",
                                            "prompt": "fix the parser in src/parse.py and update docs/API.md"}))
    ctx = o["hookSpecificOutput"]["additionalContext"]
    assert o["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    assert "act=" in ctx and "c1)" in ctx and len(ctx) <= 1200
    assert run("post-tool-use.py", {**base, "hook_event_name": "PostToolUse", "tool_name": "Edit",
                                    "tool_input": {"file_path": str(repo / "src/parse.py")},
                                    "tool_response": {"success": True}}) == ""
    stop = json.loads(run("stop.py", {**base, "hook_event_name": "Stop", "stop_hook_active": False}))
    assert stop["decision"] == "block" and "docs/API.md" in stop["reason"] and "src/parse.py" not in stop["reason"]
    assert run("stop.py", {**base, "hook_event_name": "Stop", "stop_hook_active": True}) == ""
    assert run("session-end.py", {**base, "hook_event_name": "SessionEnd"}) == ""
    return ctx


def test_hooks_server_down(tmp_path):
    ctx = session_flow(tmp_path)
    assert "(rules)" in ctx


def test_hooks_server_up(tmp_path, live):
    ctx = session_flow(tmp_path)
    assert "intent=command" in ctx


def test_garbage_input_never_breaks():
    for name in ("prompt-submit.py", "post-tool-use.py", "stop.py", "session-end.py"):
        r = subprocess.run([sys.executable, str(HOOKS / name)], input="not json", capture_output=True, text=True,
                           timeout=30)
        assert r.returncode == 0 and "Traceback" not in r.stdout


def test_coding_prompts_are_not_routed_to_lulu_tools(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    for p in ["schedule the training job for the director model and log the events",
              "what's the forecast accuracy of the model on the rain dataset?"]:
        o = json.loads(run("prompt-submit.py", {"session_id": "s2", "cwd": str(repo), "prompt": p}))
        assert "mcp__whissle__" not in o["hookSpecificOutput"]["additionalContext"], p
    weather = {"session_id": "s3", "cwd": str(repo), "prompt": "what's the weather in Austin?"}
    # Local only (no Whissle account): there are no cloud tools, so nothing is routed to them.
    assert "mcp__whissle__" not in json.loads(run("prompt-submit.py", weather))["hookSpecificOutput"]["additionalContext"]
    # With an account (a dummy id, cloud backend pointed at a dead port so nothing leaves the machine): routed.
    cloud = {"WHISSLE_USER_ID": "test-device", "WHISSLE_BACKEND_URL": "http://127.0.0.1:9"}
    o = json.loads(run("prompt-submit.py", dict(weather, session_id="s4"), cloud))
    assert "mcp__whissle__get_weather" in o["hookSpecificOutput"]["additionalContext"]
