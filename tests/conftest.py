import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
LIVE = os.environ.get("LULU_TEST_SERVER", "http://127.0.0.1:8100")


@pytest.fixture(autouse=True)
def lulu_home(tmp_path, monkeypatch):
    """Every test gets its own ~/.lulu, no cloud calls, no server autostart, and the model server DOWN unless a test
    asks for the live one."""
    monkeypatch.setenv("LULU_HOME", str(tmp_path / "lulu"))
    monkeypatch.setenv("LULU_AUTOSTART", "0")
    monkeypatch.setenv("LULU_SECRETS_BACKEND", "file")      # never the real keychain
    monkeypatch.setenv("WHISSLE_API_TOKEN", "")
    monkeypatch.setenv("WHISSLE_USER_ID", "")
    monkeypatch.setenv("LULU_USER", "test-user")
    monkeypatch.setenv("WHISSLE_MODEL_SERVER", "http://127.0.0.1:9")
    import lulu_arc.wms as wms
    monkeypatch.setattr(wms, "HOME", tmp_path / "lulu")
    monkeypatch.setattr(wms, "WHISSLE_HOME", tmp_path / "whissle")   # never this machine's shared install
    monkeypatch.setenv("WHISSLE_HOME", str(tmp_path / "whissle"))  # hook subprocesses too (leases, server.json)
    yield tmp_path / "lulu"


def live_up() -> bool:
    import json
    import urllib.request
    try:
        with urllib.request.urlopen(LIVE + "/health", timeout=1) as r:
            return bool(json.loads(r.read()).get("models", {}).get("arc_tagger", {}).get("loaded"))
    except Exception:  # noqa: BLE001
        return False


@pytest.fixture
def live(monkeypatch):
    if not live_up():
        pytest.skip("live model server not reachable")
    monkeypatch.setenv("WHISSLE_MODEL_SERVER", LIVE)
    # A server started by `lulu-arc serve` requires its per-install token (~/.lulu/wms.json): the tests' scratch
    # LULU_HOME does not have it, so pass the real one (or LULU_TEST_TOKEN) through.
    import json
    tok = os.environ.get("LULU_TEST_TOKEN")
    if not tok:
        try:
            tok = ""
            for f in (Path.home() / ".whissle" / "server.json", Path.home() / ".lulu" / "wms.json"):
                if f.exists():
                    tok = json.loads(f.read_text()).get("token", "")
                    break
        except Exception:  # noqa: BLE001
            tok = ""
    if tok:
        monkeypatch.setenv("WMS_TOKEN", tok)
    return LIVE
