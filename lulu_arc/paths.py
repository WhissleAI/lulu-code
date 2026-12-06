"""Where lulu-arc keeps things. Everything is local, under ~/.lulu (LULU_HOME), never in the user's repository.

    ~/.lulu/wms.json                  the model server this install talks to ({"url", "token"}), written by `lulu-arc serve`
    ~/.lulu/models/                   model assets (linked from Outpost Luna when it is installed)
    ~/.lulu/logs/                     model server + indexer logs
    ~/.lulu/sessions/<id>.json        one coding session's state (turns, checklist, counters)
    ~/.lulu/projects/<hash>/          one repository: ledger.db (entities, decisions), rag/ (code index)
"""
from __future__ import annotations

import getpass
import hashlib
import json
import os
import platform
import re
import subprocess
from pathlib import Path


def home() -> Path:
    return Path(os.environ.get("LULU_HOME") or Path.home() / ".lulu")


def project_root(cwd: str | None) -> Path:
    """The git root of `cwd` (the folder itself when it is not in a repository)."""
    c = Path(cwd or os.getcwd())
    try:
        r = subprocess.run(["git", "-C", str(c), "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                           timeout=2)
        if r.returncode == 0 and r.stdout.strip():
            return Path(r.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return c


def project_dir(cwd: str | None) -> Path:
    root = project_root(cwd)
    h = hashlib.sha1(str(root.resolve()).encode()).hexdigest()[:12]
    d = home() / "projects" / h
    d.mkdir(parents=True, exist_ok=True)
    meta = d / "project.json"
    if not meta.exists():
        meta.write_text(json.dumps({"root": str(root)}))
    return d


def session_file(session_id: str) -> Path:
    sid = re.sub(r"[^A-Za-z0-9_.-]", "_", session_id or "default")[:80]
    d = home() / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{sid}.json"


def local_user() -> str:
    """The director's user key: LULU_USER, else the cached Whissle id, else a stable hash of user@host. Never sent
    anywhere but the local model server."""
    if os.environ.get("LULU_USER"):
        return re.sub(r"[^A-Za-z0-9_.-]", "_", os.environ["LULU_USER"])[:64]
    try:
        uid = json.loads((Path.home() / ".claude-voice" / ".resolved_uid").read_text()).get("uid")
        if uid:
            return "w_" + hashlib.sha1(uid.encode()).hexdigest()[:16]
    except Exception:  # noqa: BLE001
        pass
    try:
        who = f"{getpass.getuser()}@{platform.node()}"
    except Exception:  # noqa: BLE001
        who = "local"
    return "u_" + hashlib.sha1(who.encode()).hexdigest()[:16]
