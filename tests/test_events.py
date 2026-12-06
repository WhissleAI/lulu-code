import json
from pathlib import Path

import pytest

from lulu_arc import events

SPEC = Path(__file__).resolve().parents[3] / "whissle-model-server" / "apps" / "lulu-code.json"
TAG_Q = {"utterances": [{"act": [{"tag": "discourse.act.question", "p": 0.99}]}], "spans": [], "events": []}
TAG_C = {"utterances": [{"act": [{"tag": "discourse.act.command_request", "p": 0.98}]}], "spans": [], "events": []}


@pytest.mark.parametrize("text,tag,turn,act", [
    ("refactor src/a.py and update src/b.ts, then fix c.go", TAG_C, 0, "PARALLELIZE"),
    ("add tests, update the docs and bump the version", TAG_C, 0, "PLAN_FIRST"),
    ("why does parse_config fail on empty input?", TAG_Q, 0, "EXPLAIN"),
    ("no that's wrong, revert the last change", None, 2, "CORRECT"),
    ("continue", None, 3, "CONTINUE"),
    ("fix it", None, 0, "CLARIFY"),
    ("add a retry to fetchUser in src/api.ts", TAG_C, 1, "DIRECT"),
    ("plan the migration to the new auth service", TAG_C, 0, "PLAN_FIRST"),
])
def test_rules(text, tag, turn, act):
    ev, info = events.prompt_event(text, tag, {"turn_index": turn})
    assert info["act"] == act, (text, info["act"])
    assert ev["rules_act"] == act and ev["decide"] and ev["kind"] == "user_prompt"


def test_event_keys_match_server_spec():
    if not SPEC.exists():
        pytest.skip("whissle-model-server checkout not beside this repo")
    f = json.loads(SPEC.read_text())["director"]["spec"]["features"]
    ev, _ = events.prompt_event("refactor src/a.py and run the tests", TAG_C, {"turn_index": 1, "prev_act": "DIRECT"})
    evs = [ev, events.tool_event("Edit", True, ["a.py"]), events.stop_event(1, 0, 1)]
    for e in evs:
        assert e["kind"] in f["kinds"]
        assert set(e["num"]) <= set(f["num"]), set(e["num"]) - set(f["num"])
        for k, v in (e.get("cats") or {}).items():
            assert k in f["cats"]
            assert v is None or v in f["cats"][k], (k, v)
    assert set(events.ACTS) == set(json.loads(SPEC.read_text())["director"]["spec"]["heads"][0]["labels"])


def test_redaction_masks_pii_and_secrets():
    tag = {"spans": [{"type": "safety.pii.private_name", "text": "Priya", "start": 3, "end": 4}]}
    arc = events.arc_read(tag)
    clean = events.redact("email Priya the key sk-abcdefghijklmnop1234", arc)
    assert "Priya" not in clean and "<pii>" in clean and "<secret>" in clean
    # Arc reads paths as contacts: those are never masked
    assert events.arc_read({"spans": [{"type": "safety.pii.private_contact", "text": "src/a.ts"}]})["pii"] == []
