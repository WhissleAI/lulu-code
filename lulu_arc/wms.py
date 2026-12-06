"""The whissle-model-server client: stdlib only (hooks start in ~40 ms and must never import httpx or numpy).

Every call fails open: a server that is down, slow or missing a model returns None and the caller carries on without
it. Timeouts are short because a hook blocks the user's Enter key.

Discovery: WHISSLE_MODEL_SERVER (e.g. http://127.0.0.1:8100), else ~/.whissle/server.json (the shared install,
written by whissle-model-server's install.py: every local Whissle app uses the same server), else ~/.lulu/wms.json
(older `lulu-arc serve` runs), else http://127.0.0.1:8100. Token: WMS_TOKEN, else the one in that file.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

HOME = Path(os.environ.get("LULU_HOME") or Path.home() / ".lulu")
APP = "lulu-code"


WHISSLE_HOME = Path(os.environ.get("WHISSLE_HOME") or Path.home() / ".whissle")


def _conf() -> dict:
    for f in (WHISSLE_HOME / "server.json", HOME / "wms.json"):
        try:
            return json.loads(f.read_text())
        except Exception:  # noqa: BLE001
            continue
    return {}


def base_url() -> str:
    return (os.environ.get("WHISSLE_MODEL_SERVER") or _conf().get("url") or "http://127.0.0.1:8100").rstrip("/")


def token() -> str:
    return os.environ.get("WMS_TOKEN") or _conf().get("token") or ""


def _req(method: str, path: str, body: dict | None = None, timeout: float = 1.5):
    headers = {"Content-Type": "application/json"}
    t = token()
    if t:
        headers["Authorization"] = f"Bearer {t}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base_url() + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"null")
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None


def health(timeout: float = 0.6):
    return _req("GET", "/health", timeout=timeout)


def tag(text: str, domain: str = "assistant", timeout: float = 1.5):
    """Arc Tagger read-out of `text`, or None. The tagger sees at most the first 2000 characters (prompts with pasted
    logs are long; intent lives in the prose)."""
    return _req("POST", "/v1/tag", {"text": text[:2000], "domain": domain}, timeout)


def embed(texts: list[str], kind: str = "query", timeout: float = 3.0):
    r = _req("POST", "/v1/embed", {"texts": texts, "kind": kind}, timeout)
    return r.get("vectors") if r else None


def director_step(user: str, stream: str, event: dict, timeout: float = 0.8):
    return _req("POST", f"/v1/director/{APP}/step", {"user": user, "stream_id": stream, "event": event}, timeout)


def director_outcome(user: str, turn_id: str, label: dict | None = None, reward: float | None = None,
                     source: str = "", timeout: float = 0.8):
    return _req("POST", f"/v1/director/{APP}/outcome",
                {"user": user, "turn_id": turn_id, "label": label or {}, "reward": reward, "source": source}, timeout)


def director_stats(user: str = "", timeout: float = 1.0):
    q = f"?user={user}" if user else ""
    return _req("GET", f"/v1/director/{APP}/stats{q}", timeout=timeout)
