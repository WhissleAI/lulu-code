"""The hook logic, client-neutral: Claude Code hooks (hooks/*.py) and `lulu-arc hook <name>` (OpenCode, others) both
call these. Each takes the hook's JSON input and returns a plain dict:

    on_prompt        -> {"context": str, "act", "by", "turn_id", ...}
    on_post_tool     -> {"context": str | None}
    on_stop          -> {"block": reason | None}
    on_session_start -> {"context": str}
    on_session_end   -> {}

Fails open everywhere: no model server, no director route, no git, a broken session file -> the rules and plain text.
"""
from __future__ import annotations

import os
import re
import sys
import time
import uuid
from pathlib import Path

from . import checklist, events, rag, session, wms
from .ledger import Ledger
from .paths import local_user
from .signals import extract

HOOKS_DIR = Path(__file__).resolve().parents[1] / "hooks"
if str(HOOKS_DIR) not in sys.path:
    sys.path.insert(0, str(HOOKS_DIR))

MAX_CONTEXT = 1200
DIRECTIVES = {
    "DIRECT": "",
    "PLAN_FIRST": "Write a short todo plan of the steps first (TodoWrite), then execute it.",
    "PARALLELIZE": "These asks are independent: dispatch one subagent per group in parallel, then integrate and verify.",
    "CLARIFY": "Too little to act on safely: ask ONE focused question before editing anything.",
    "EXPLAIN": "This is a question: answer it (read code as needed); do not edit files unless asked.",
    "CORRECT": "The user is correcting the previous turn: acknowledge briefly, then fix or revert that change first.",
    "CONTINUE": "Continue the current plan from where it stopped.",
}
CODE_WORDS = re.compile(r"\b(?:code|coding|function|method|class|bug|fix|test|tests|repo|commit|branch|merge|deploy|"
                        r"build|compile|refactor|lint|api|endpoint|server|client|module|package|import|script|"
                        r"model|models|train\w*|director|hook|hooks|query|database|schema|config|integrat\w*|"
                        r"implement\w*|feature|pr|issue|stack ?trace|error|exception|crash|log|logs)\b", re.I)


def _shared():
    try:
        import shared  # hooks/shared.py: emotion, Lulu routing, cloud profile log
        return shared
    except Exception:  # noqa: BLE001
        return None


def _route_non_coding(text: str, sig, tag: dict | None) -> tuple[str, str]:
    """The old Lulu MCP routing (weather, calendar, ...), gated so coding prompts are never misrouted: no code
    entities, no coding vocabulary, short, and Arc reads a question or a request."""
    sh = _shared()
    if not sh:
        return "", ""
    if (sig.files or sig.symbols or sig.urls or sig.n_code_blocks or sig.n_errors or CODE_WORDS.search(text)
            or len(text.split()) > 30):
        return "", ""
    arc = events.arc_read(tag)
    if tag and max(arc["question"], arc["command"]) < 0.5:
        return "", ""
    return sh.detect_mode(text)


def _compact(parts: list[str]) -> str:
    out = ""
    for p in parts:
        if not p:
            continue
        add = (" | " if out else "") + p
        if len(out) + len(add) > MAX_CONTEXT:
            break
        out += add
    return out


def on_prompt(data: dict, client: str = "claude-code") -> dict:
    prompt = (data.get("prompt") or "").strip()
    if not prompt:
        return {"context": ""}
    sid = data.get("session_id") or "default"
    cwd = data.get("cwd") or os.getcwd()
    now = time.time()
    st = session.load(sid)
    fst = session.features_state(st, now)
    turn = fst["turn_index"]
    sh = _shared()
    emotion = sh.infer_emotion(prompt)[0] if sh else "NEUTRAL"
    voice = "<!-- voice:" in prompt

    tag = wms.tag(prompt)
    sig = extract(prompt)
    ents = sig.entities()
    try:
        led = Ledger(cwd)
    except Exception:  # noqa: BLE001
        led = None
    known = led.known(ents) if led else []

    rag_hits = []
    ev, info = events.prompt_event(prompt, tag, fst, client=client, emotion=emotion, voice=voice,
                                   known_hits=len(known))
    act, needs = info["act"], info["needs"]
    if needs.get("rag_context") or act in ("EXPLAIN", "PLAN_FIRST", "PARALLELIZE") or (sig.symbols and not sig.files):
        try:
            rag_hits = rag.query(cwd, prompt, sig.symbols, k=4)
        except Exception:  # noqa: BLE001
            rag_hits = []
        if rag_hits:
            ev["num"]["rag_top"] = max(h.get("cos", 0.0) for h in rag_hits)

    # Outcomes for the previous turn, read from this prompt (the director learns from them).
    user = local_user()
    for tid, label, reward, src in session.label_previous(st, prompt, sig, info["situation"]):
        wms.director_outcome(user, tid, label, reward, src)

    turn_id = uuid.uuid4().hex
    ev["turn_id"] = turn_id
    by, p = "rules", None
    resp = wms.director_step(user, sid, ev)
    if resp and resp.get("act") in events.ACTS:
        act, by, p = resp["act"], resp.get("by", "model"), resp.get("p")
        if isinstance(resp.get("needs"), dict):
            needs = {k: bool(v) if isinstance(v, bool) else float(v) >= 0.5 for k, v in resp["needs"].items()}
    if info["situation"] == "correction" and turn > 0 and sig.flags.get("correction"):
        wms.director_outcome(user, turn_id, {"act": "CORRECT"}, None, "self_evident")

    facts_new, related, facts = [], [], []
    if led:
        try:
            led.record(ents + [("person", x) for x in info["arc"]["persons"]] +
                       [("term", x) for x in info["arc"]["entities"]], sid, turn, "ear" if voice else "prompt", now)
            facts_new = led.capture_facts(sig.sentences, info["arc"]["inform"], sid, now)
            related = led.related(ents, k=4, now=now)
            if needs.get("recall_memory") or act in ("CORRECT", "CONTINUE", "PLAN_FIRST"):
                facts = led.facts(3)
            led.close()
        except Exception:  # noqa: BLE001
            pass

    new_items = []
    stated = " ".join(t for _, t in facts_new).lower()
    asks = [a for a in sig.asks if a.text.lower() not in stated]   # a stated rule ("we use uv") is not a task
    if asks and act not in ("EXPLAIN", "CLARIFY", "CONTINUE"):
        new_items = checklist.add_items(st, asks, turn)

    arc = info["arc"]
    intent = ("command" if arc["command"] >= max(arc["question"], 0.5) else
              "question" if arc["question"] >= 0.5 else "statement" if arc["inform"] >= 0.5 else "unclear")
    head = f"[Lulu·Arc] intent={intent} act={act}" + (f" ({by} {p:.2f})" if p is not None else f" ({by})")
    parts = [head + (f" emotion={emotion}" if emotion != "NEUTRAL" else ""), DIRECTIVES.get(act, "")]
    if new_items:
        parts.append("checklist: " + " ".join(f"{i['id']}) {i['text'][:80]}" for i in new_items[:6]))
    elif checklist.open_items(st) and act in ("CONTINUE", "CORRECT"):
        parts.append("open: " + " ".join(f"{i['id']}) {i['text'][:60]}" for i in checklist.open_items(st)[:4]))
    if needs.get("verify") and act not in ("EXPLAIN", "CLARIFY"):
        parts.append("verify each item (tests/build) before finishing")
    if related:
        parts.append("related: " + ", ".join(v for _, v, _ in related))
    if facts:
        parts.append("remember: " + "; ".join(t[:90] for _, _, t in facts))
    if facts_new:
        parts.append("noted: " + "; ".join(t[:80] for _, t in facts_new))
    if rag_hits:
        parts.append("code: " + ", ".join(f"{h['path']}:{h['start']}-{h['end']}" + (f" ({h['defs'][:40]})" if h["defs"]
                                         else "") for h in rag_hits))
    mode, tool = _route_non_coding(prompt, sig, tag)
    if mode and tool:
        parts.append(f"non-coding ({mode}): use mcp__whissle__{tool}, not Bash or web search")
    ctx = _compact(parts)

    st.update({"session_id": sid, "turn_index": turn, "last_prompt_t": now, "cwd": cwd,
               "turn": {"turn_id": turn_id, "index": turn, "act": act, "by": by, "needs": needs,
                        "n_asks": len(sig.asks), "tools": 0, "errors": 0, "files": [], "subagents": 0,
                        "situation": info["situation"], "t": now}})
    try:
        session.save(st)
    except Exception:  # noqa: BLE001
        pass
    if sh:
        uid = sh.resolve_user_id()
        if uid:
            sh.fire_async_profile_log(info["clean"], uid)
    return {"context": ctx, "act": act, "by": by, "p": p, "turn_id": turn_id, "needs": needs,
            "items": [i["id"] for i in new_items], "situation": info["situation"]}


def on_post_tool(data: dict) -> dict:
    sid = data.get("session_id") or "default"
    tool = data.get("tool_name") or ""
    inp = data.get("tool_input") or {}
    resp = data.get("tool_response")
    st = session.load(sid)
    ev = checklist.evidence(st, tool, inp, resp)
    cur = st.setdefault("turn", {})
    cur["tools"] = cur.get("tools", 0) + 1
    cur["errors"] = cur.get("errors", 0) + (0 if ev["ok"] else 1)
    if ev["edit"]:
        cur["files"] = list(dict.fromkeys(cur.get("files", []) + ev["files"]))[:50]
    if tool in ("Task", "Agent"):
        cur["subagents"] = cur.get("subagents", 0) + 1
    try:
        session.save(st)
    except Exception:  # noqa: BLE001
        pass
    if ev["files"]:
        try:
            led = Ledger(data.get("cwd") or st.get("cwd"))
            root = str(Path(data.get("cwd") or st.get("cwd") or ".").resolve())
            rel = [f[len(root) + 1:] if f.startswith(root + "/") else f for f in ev["files"]]
            led.record([("file", f) for f in rel], sid, st.get("turn_index", 0), "tool")
            led.close()
        except Exception:  # noqa: BLE001
            pass
    wms.director_step(local_user(), sid, events.tool_event(tool, ev["ok"], ev["files"]), timeout=0.4)
    return {"context": None, "changed": ev["changed"]}


def on_stop(data: dict) -> dict:
    sid = data.get("session_id") or "default"
    st = session.load(sid)
    reason, missing = checklist.stop_decision(st, bool(data.get("stop_hook_active")))
    o, v = checklist.counts(st)
    user = local_user()
    wms.director_step(user, sid, events.stop_event(o, v, len(missing)), timeout=0.4)
    cur = st.get("turn") or {}
    if missing and cur.get("turn_id") and st.get("verify_labeled_turn") != st.get("turn_index"):
        st["verify_labeled_turn"] = st.get("turn_index")
        wms.director_outcome(user, cur["turn_id"], {"needs": {"verify": 1}}, None, "stop_missing")
    try:
        session.save(st)
    except Exception:  # noqa: BLE001
        pass
    return {"block": reason, "missing": [i["id"] for i in missing]}


def ensure_server(spawn: bool = True) -> bool:
    if wms.health(timeout=0.4):
        return True
    if spawn and os.environ.get("LULU_AUTOSTART", "1") != "0":
        try:
            import subprocess
            subprocess.Popen([sys.executable, "-m", "lulu_arc.cli", "serve", "--quiet"],
                             cwd=str(Path(__file__).resolve().parents[1]), stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            pass
    return False


def on_session_start(data: dict) -> dict:
    sid = data.get("session_id") or "default"
    cwd = data.get("cwd") or os.getcwd()
    up = ensure_server()
    try:
        if rag.stale(cwd):
            rag.spawn_build(cwd)
    except Exception:  # noqa: BLE001
        pass
    parts = [f"[Lulu·Arc] local models {'ready' if up else 'starting'}: entity ledger, checklists (verified at "
             "Stop), code pointers and a director that learns how you work."]
    try:
        led = Ledger(cwd)
        top = led.top(6)
        facts = led.facts(4)
        led.close()
        if top:
            parts.append("recent: " + ", ".join(v for _, v, _ in top))
        if facts:
            parts.append("project notes: " + "; ".join(t[:100] for _, _, t in facts))
    except Exception:  # noqa: BLE001
        pass
    st = session.load(sid)
    op = checklist.open_items(st)
    if op:
        parts.append("open checklist: " + " ".join(f"{i['id']}) {i['text'][:70]}" for i in op[:5]))
    return {"context": _compact(parts)}


def on_session_end(data: dict) -> dict:
    """Prune session files older than 30 days; refresh the code index in the background."""
    cutoff = time.time() - 30 * 86400
    try:
        for p in (wms.HOME / "sessions").glob("*.json"):
            if p.stat().st_mtime < cutoff:
                p.unlink()
    except OSError:
        pass
    try:
        rag.spawn_build(data.get("cwd"))
    except Exception:  # noqa: BLE001
        pass
    return {}
