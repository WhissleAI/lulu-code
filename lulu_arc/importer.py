"""`lulu-arc import`: learn from the Claude Code sessions already on this machine (~/.claude/projects/*/*.jsonl).

Each past session is replayed, in order and at its own timestamps, through the same code the live hooks run:
prompts -> engine.on_prompt (Arc read-out, entity ledger, stated rules, checklist, director step + the outcome
labels the next prompt implies), tool calls -> engine.on_post_tool (checklist evidence, touched files), the end of
each assistant turn -> engine.on_stop. So each project's memory fills up, and the director gets real labels from how
you reacted (corrections, undo, "continue", asks left undone) and fits your personal adapter.

Everything stays on this machine. Prompts are redacted before any log (keys -> <secret>, Arc personal names ->
<pii>). Keys found in old prompts are masked but NOT put in the keychain unless --capture-secrets. Client-injected
turns (system reminders, task notifications, command output) are skipped, as live. The replay does no code search.

Already-imported sessions are remembered (~/.lulu/imported.json) and skipped; a session written to in the last
10 minutes (one still open) is skipped too unless --include-active.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path

CLAUDE_PROJECTS = Path.home() / ".claude" / "projects"
MAX_LINE = 4 << 20
# Written into the transcript by Claude Code itself; the live UserPromptSubmit hook never sees these.
NOT_PROMPTS = ("[Request interrupted by user", "This session is being continued from a previous conversation")        # transcript lines above 4 MB are request blobs, never a prompt


def _ts(s: str | None) -> float | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _text(content) -> str | None:
    """A user entry's typed text, or None for tool results / non-text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        if any(isinstance(x, dict) and x.get("type") == "tool_result" for x in content):
            return None
        parts = [x.get("text", "") for x in content if isinstance(x, dict) and x.get("type") == "text"]
        return "\n".join(p for p in parts if p) or None
    return None


def events(path: Path):
    """Yield ("prompt", t, cwd, text) | ("tool", t, cwd, name, input, response) | ("stop", t, cwd) in file order."""
    pending: dict[str, tuple[str, dict]] = {}
    in_turn = False
    cwd = None
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            if len(line) > MAX_LINE or ('"user"' not in line and '"assistant"' not in line):
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            typ = d.get("type")
            if typ not in ("user", "assistant") or d.get("isSidechain") or d.get("isMeta"):
                continue
            cwd = d.get("cwd") or cwd
            t = _ts(d.get("timestamp"))
            msg = d.get("message") if isinstance(d.get("message"), dict) else {}
            content = msg.get("content")
            if typ == "assistant":
                in_turn = True
                for x in content if isinstance(content, list) else []:
                    if isinstance(x, dict) and x.get("type") == "tool_use" and x.get("id"):
                        pending[x["id"]] = (x.get("name") or "", x.get("input") or {})
                continue
            if isinstance(content, list):
                for x in content:
                    if isinstance(x, dict) and x.get("type") == "tool_result" and x.get("tool_use_id") in pending:
                        name, inp = pending.pop(x["tool_use_id"])
                        body = x.get("content")
                        if isinstance(body, list):
                            body = "\n".join(y.get("text", "") for y in body if isinstance(y, dict))
                        resp = {"stdout": str(body or "")[-4000:], "is_error": bool(x.get("is_error"))}
                        yield ("tool", t, cwd, name, inp, resp)
            text = _text(content)
            if text is not None and text.strip():
                if in_turn:
                    yield ("stop", t, cwd)
                    in_turn = False
                yield ("prompt", t, cwd, text)
    if in_turn:
        yield ("stop", None, cwd)


def sessions(root: Path | None = None) -> list[Path]:
    return sorted((root or CLAUDE_PROJECTS).glob("*/*.jsonl"), key=lambda p: p.stat().st_mtime)


def run(dry_run: bool = False, include_active: bool = False, capture_secrets: bool = False,
        project: str = "", limit: int = 0, fit: bool = True, out=print) -> dict:
    # Local only: no cloud profile log during a replay, no server autostart from inside it.
    for k in ("WHISSLE_API_TOKEN", "WHISSLE_USER_ID"):
        os.environ.pop(k, None)
    from lulu_arc import engine, paths, rag, secrets, session, wms
    from lulu_arc.engine import is_system_prompt

    reg_f = paths.home() / "imported.json"
    try:
        reg = json.loads(reg_f.read_text())
    except (OSError, ValueError):
        reg = {}
    todo = []
    for p in sessions():
        if p.stem in reg or (project and project not in str(p.parent.name)):
            continue
        if not include_active and time.time() - p.stat().st_mtime < 600:
            continue
        todo.append(p)
    if limit:
        todo = todo[-limit:]
    tot = {"sessions": 0, "prompts": 0, "tools": 0, "skipped_system": 0, "secrets_masked": 0, "projects": set()}
    if not todo:
        out("nothing new to import")
        return {**tot, "projects": 0}
    if not dry_run and not wms.health(timeout=1.0):
        engine.ensure_server()
        for _ in range(60):
            if wms.health(timeout=1.0):
                break
            time.sleep(1)
        else:
            out("model server is not up: start a Claude Code session or run `lulu-arc serve`, then retry")
            return {**tot, "projects": 0, "error": "server down"}

    # The replay runs at each event's own time: memory recency and session features see the real gaps.
    real_time = time.time
    clock = [real_time()]
    rag_query, capture, lease_has = rag.query, secrets.Vault.capture, wms.lease_has
    rag.query = lambda *a, **k: []
    wms.lease_has = lambda sid: True             # replayed sessions take no lease of their own (one for the import)
    if not capture_secrets:
        secrets.Vault.capture = lambda self, text, source="prompt": []
    lease = f"import-{os.getpid()}"
    if not dry_run:
        wms.lease_add(lease, os.getpid())        # keep an on-demand server up for the whole replay
    try:
        for i, p in enumerate(todo, 1):
            sid = "import-" + p.stem
            n = {"prompts": 0, "tools": 0}
            t0 = real_time()
            for ev in events(p):
                kind, t, cwd = ev[0], ev[1], ev[2]
                if t:
                    clock[0] = t
                if not cwd:
                    continue
                if kind == "prompt":
                    text = ev[3]
                    if is_system_prompt(text) or text.lstrip().startswith(NOT_PROMPTS):
                        tot["skipped_system"] += 1
                        continue
                    tot["secrets_masked"] += len(secrets.detect(text))
                    n["prompts"] += 1
                    tot["projects"].add(str(paths.project_root(cwd)))
                    if not dry_run:
                        time.time = lambda: clock[0]
                        try:
                            engine.on_prompt({"prompt": text, "session_id": sid, "cwd": cwd})
                        finally:
                            time.time = real_time
                elif kind == "tool":
                    n["tools"] += 1
                    if not dry_run:
                        time.time = lambda: clock[0]
                        try:
                            engine.on_post_tool({"session_id": sid, "cwd": cwd, "tool_name": ev[3],
                                                 "tool_input": ev[4], "tool_response": ev[5]})
                        finally:
                            time.time = real_time
                elif kind == "stop" and not dry_run:
                    time.time = lambda: clock[0]
                    try:
                        engine.on_stop({"session_id": sid, "cwd": cwd, "stop_hook_active": False})
                    finally:
                        time.time = real_time
            tot["sessions"] += 1
            tot["prompts"] += n["prompts"]
            tot["tools"] += n["tools"]
            out(f"[{i}/{len(todo)}] {p.parent.name[-40:]}/{p.stem[:8]}: {n['prompts']} prompts, {n['tools']} tool "
                f"calls ({real_time() - t0:.1f} s)")
            if not dry_run:
                reg[p.stem] = {"prompts": n["prompts"], "tools": n["tools"], "at": int(real_time())}
                reg_f.parent.mkdir(parents=True, exist_ok=True)
                reg_f.write_text(json.dumps(reg))
                try:
                    session.session_file(sid).unlink()
                except OSError:
                    pass
    finally:
        time.time = real_time
        rag.query, secrets.Vault.capture, wms.lease_has = rag_query, capture, lease_has
        if not dry_run:
            wms.lease_drop(lease)
    if not dry_run:
        from lulu_arc.ledger import Ledger
        for root in tot["projects"]:
            try:
                led = Ledger(root)
                led.prune_noise()
                led.close()
            except Exception:  # noqa: BLE001
                pass
    res = {**tot, "projects": len(tot["projects"])}
    if not dry_run and fit and tot["prompts"]:
        out("fitting your personal director adapter on the imported labels ...")
        r = wms._req("POST", f"/v1/director/{wms.APP}/train",
                     {"user": paths.local_user(), "kind": "personal", "wait": True}, timeout=300)
        res["fit"] = r
    return res
