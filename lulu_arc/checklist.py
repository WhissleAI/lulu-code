"""Checklists: a prompt's asks become items; tool calls are the evidence; Stop verifies.

An item: {id, turn, text, verb, targets, status: open|done|verified|dropped, evidence: [...]}.

    PostToolUse  Edit/Write on a file an item targets (or a symbol it names appearing in the edit) -> done;
                 a test / build / lint command that passes after an item was done -> verified;
                 a command an item asks for ("run the migrations") -> done when it ran, verified when it exited 0;
                 Read/Grep of a target satisfies a read-only ask (explain / investigate / review / find).
    Stop         items of the current turn still open -> block ONCE with the list (never when stop_hook_active,
                 never twice in a turn, never after a CLARIFY / EXPLAIN turn); LULU_VERIFY=block|note|off.
"""
from __future__ import annotations

import os
import re
import time

READ_VERBS = {"explain", "describe", "investigate", "find", "review", "show", "list", "trace", "check", "debug",
              "profile", "design", "document"}
RUN_VERBS = {"run", "rerun", "deploy", "install", "build", "test", "lint", "push", "merge", "start", "stop", "ship"}
RE_TESTCMD = re.compile(r"\b(pytest|py\.test|unittest|jest|vitest|mocha|go test|cargo test|npm (?:run )?test|"
                        r"pnpm (?:run )?test|yarn test|bun test|make (?:test|check)|tox|nox|ctest|rspec|phpunit|"
                        r"gradle\w* test|mvn test|swift test|xcodebuild test|tsc\b|eslint|ruff|mypy|pyright|"
                        r"npm run (?:lint|typecheck|build)|cargo (?:check|clippy|build)|go (?:vet|build))")
RE_FAIL = re.compile(r"\b(\d+ failed|FAILED|FAIL\b|Error:|error\[|Traceback|failures?=\d*[1-9]|exit code [1-9]|"
                     r"npm ERR!|✗|✘)", re.I)


def mode() -> str:
    m = (os.environ.get("LULU_VERIFY") or "block").lower()
    return m if m in ("block", "note", "off") else "block"


def add_items(state: dict, asks, turn: int) -> list[dict]:
    """New items for this turn's asks (one per ask; a repeat of an open item's text is not added twice)."""
    items = state.setdefault("checklist", [])
    open_texts = {i["text"].lower() for i in items if i["status"] == "open"}
    new = []
    for a in asks:
        if a.text.lower() in open_texts:
            continue
        it = {"id": f"c{len(items) + 1}", "turn": turn, "text": a.text, "verb": a.verb,
              "targets": list(dict.fromkeys(a.files + a.symbols)), "status": "open", "evidence": [], "t": time.time()}
        items.append(it)
        new.append(it)
    return new


def _match_file(target: str, path: str) -> bool:
    t, p = target.lstrip("./"), path.replace("\\", "/")
    return p.endswith("/" + t) or p == t or p.endswith(t) or (("/" not in t) and p.rsplit("/", 1)[-1] == t)


def _resp_text(resp) -> str:
    if isinstance(resp, str):
        return resp[-4000:]
    if isinstance(resp, dict):
        parts = [str(resp.get(k, "")) for k in ("stdout", "stderr", "output", "error", "content", "result")]
        return "\n".join(parts)[-4000:]
    return str(resp)[-4000:] if resp is not None else ""


def tool_ok(tool: str, resp) -> bool:
    if isinstance(resp, dict):
        if resp.get("is_error") or resp.get("isError") or resp.get("interrupted"):
            return False
        for k in ("exit_code", "exitCode", "returncode", "code"):
            if isinstance(resp.get(k), int):
                return resp[k] == 0
        if resp.get("success") is False:
            return False
    if tool == "Bash":
        return not RE_FAIL.search(_resp_text(resp))
    return True


def tool_files(tool: str, inp: dict) -> list[str]:
    inp = inp or {}
    fs = [inp.get(k) for k in ("file_path", "path", "notebook_path", "filePath") if isinstance(inp.get(k), str)]
    for e in inp.get("edits") or []:
        if isinstance(e, dict) and isinstance(e.get("file_path"), str):
            fs.append(e["file_path"])
    return list(dict.fromkeys(fs))


def evidence(state: dict, tool: str, inp: dict, resp) -> dict:
    """Apply one tool call to the open items. Returns a summary {files, ok, test, changed: [item ids]}."""
    inp = inp or {}
    ok = tool_ok(tool, resp)
    files = tool_files(tool, inp)
    cmd = inp.get("command", "") if tool == "Bash" else ""
    is_test = bool(cmd and RE_TESTCMD.search(cmd))
    blob = " ".join(str(inp.get(k, "")) for k in ("new_string", "content", "old_string", "pattern", "query"))
    for e in inp.get("edits") or []:
        if isinstance(e, dict):
            blob += " " + str(e.get("new_string", ""))
    edit = tool in ("Edit", "Write", "MultiEdit", "NotebookEdit", "edit", "write", "patch")
    read = tool in ("Read", "Grep", "Glob", "read", "grep", "glob", "list")
    changed = []
    now = time.time()
    for it in state.get("checklist", []):
        if it["status"] in ("dropped", "verified"):
            continue
        hit = False
        tg = it.get("targets") or []
        if edit and ok:
            stems = {f.replace("\\", "/").rsplit("/", 1)[-1].split(".")[0].lower() for f in files}
            hit = (any(_match_file(t, f) for t in tg for f in files)
                   or any(t and t in blob for t in tg if "/" not in t and "." not in t)
                   or any(t.split(".")[-1].lower() in stems for t in tg if "/" not in t))   # embed() <- embed.py
        elif read and it["verb"] in READ_VERBS:
            hit = any(_match_file(t, f) for t in tg for f in files) or any(t and t in blob for t in tg)
        elif tool == "Bash" and cmd:
            words = set(re.findall(r"[a-z]+", it["text"].lower()))
            if it["verb"] in RUN_VERBS and (is_test and ({"test", "tests", "lint", "typecheck", "build"} & words)
                                           or any(w in cmd.lower() for w in words if len(w) > 3)):
                hit = True
            if is_test and ok and it["status"] == "done":
                it["status"] = "verified"
                it["evidence"].append({"t": now, "how": "check passed", "cmd": cmd[:120]})
                changed.append(it["id"])
                continue
        if hit:
            if tool == "Bash":
                it["status"] = "verified" if ok else "open"
            elif it["status"] == "open":
                it["status"] = "done"
            it["evidence"].append({"t": now, "how": tool, "files": files[:3], "cmd": cmd[:120], "ok": ok})
            changed.append(it["id"])
    return {"files": files, "ok": ok, "test": is_test, "changed": changed, "edit": edit}


def open_items(state: dict, turn: int | None = None) -> list[dict]:
    return [i for i in state.get("checklist", []) if i["status"] == "open" and (turn is None or i["turn"] == turn)]


def counts(state: dict) -> tuple[int, int]:
    cl = state.get("checklist", [])
    return sum(i["status"] == "open" for i in cl), sum(i["status"] == "verified" for i in cl)


def mark(state: dict, item_id: str, status: str) -> bool:
    for it in state.get("checklist", []):
        if it["id"] == item_id and status in ("open", "done", "verified", "dropped"):
            it["status"] = status
            it["evidence"].append({"t": time.time(), "how": "manual"})
            return True
    return False


def stop_decision(state: dict, stop_hook_active: bool) -> tuple[str | None, list[dict]]:
    """(reason to block or None, the turn's missing items). Blocks at most once per turn."""
    turn = state.get("turn_index", 0)
    cur = state.get("turn") or {}
    missing = [i for i in open_items(state, turn) if i["verb"] not in READ_VERBS]
    if (not missing or stop_hook_active or mode() != "block" or state.get("stop_blocked_turn") == turn
            or cur.get("act") in ("CLARIFY", "EXPLAIN")):
        return None, missing
    state["stop_blocked_turn"] = turn
    lines = "; ".join(f"{i['id']}) {i['text'][:90]}" for i in missing[:6])
    return (f"Lulu checklist: no evidence yet for {len(missing)} ask(s) from this turn: {lines}. Finish them, or "
            f"say explicitly which are done / not applicable and why."), missing
