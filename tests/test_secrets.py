import json
import os
import subprocess

from lulu_arc import secrets
from lulu_arc.events import redact

FAKE_OAI = "sk-proj-" + "A1b2C3d4E5f6G7h8I9j0K1l2"
FAKE_GH = "ghp_" + "x" * 36


def proj(tmp_path):
    d = tmp_path / "app"
    d.mkdir()
    subprocess.run(["git", "init", "-q", str(d)], check=True)
    (d / ".env.example").write_text("OPENAI_API_KEY=\nDATABASE_URL=\n")
    return d


def test_detect_named_bare_and_placeholders():
    t = f"export STRIPE_SECRET_KEY='abcd1234efgh5678' and my key is {FAKE_OAI}; GITHUB_TOKEN=your_token_here"
    got = dict(secrets.detect(t))
    assert got == {"STRIPE_SECRET_KEY": "abcd1234efgh5678", "OPENAI_API_KEY": FAKE_OAI}
    assert dict(secrets.detect(f"use {FAKE_GH}")) == {"GITHUB_TOKEN": FAKE_GH}
    assert secrets.detect("set API_KEY=xxxxxxxx later") == []


def test_mask_and_redact_never_keep_values():
    t = f"OPENAI_API_KEY={FAKE_OAI} please"
    assert FAKE_OAI not in secrets.mask(t) and "<secret:OPENAI_API_KEY>" in secrets.mask(t)
    assert FAKE_OAI not in redact(t, {})


def test_capture_apply_keeps_lines_and_gitignores(tmp_path):
    d = proj(tmp_path)
    (d / ".env").write_text("DEBUG=1")
    v = secrets.Vault(str(d))
    assert v.capture(f"here: OPENAI_API_KEY={FAKE_OAI}") == ["OPENAI_API_KEY"]
    assert v.capture(f"again OPENAI_API_KEY={FAKE_OAI}") == []          # unchanged -> not re-reported
    assert FAKE_OAI not in v.index.read_text()                           # index holds names only
    assert oct(os.stat(v.file).st_mode & 0o777) == "0o600"
    assert v.missing() == ["OPENAI_API_KEY"] and "OPENAI_API_KEY" in v.wanted()
    r = v.apply()
    assert r["written"] == ["OPENAI_API_KEY"] and r["gitignored"] is True
    assert FAKE_OAI not in json.dumps(r)                                 # the model only ever sees names
    assert (d / ".env").read_text() == f"DEBUG=1\nOPENAI_API_KEY={FAKE_OAI}\n"
    assert oct(os.stat(d / ".env").st_mode & 0o777) == "0o600"
    assert ".env" in (d / ".gitignore").read_text()
    assert v.apply()["written"] == []                                    # idempotent
    assert v.apply("../outside.env")["error"]


def test_failure_hint():
    out = "Error: OPENAI_API_KEY environment variable is not set"
    assert secrets.mentioned_missing(out, ["OPENAI_API_KEY", "HF_TOKEN"]) == ["OPENAI_API_KEY"]
    assert secrets.mentioned_missing("all good OPENAI_API_KEY", ["OPENAI_API_KEY"]) == []


def test_engine_prompt_masks_everywhere(tmp_path):
    from lulu_arc import engine, session
    from lulu_arc.ledger import Ledger
    d = proj(tmp_path)
    out = engine.on_prompt({"prompt": f"We use OPENAI_API_KEY={FAKE_OAI} for the summarizer. Add a retry to it.",
                            "session_id": "s1", "cwd": str(d)})
    assert "OPENAI_API_KEY" in out["context"] and FAKE_OAI not in out["context"]
    led = Ledger(str(d))
    blob = json.dumps(led.facts(20)) + json.dumps(led.top(50, ("file", "symbol", "dir", "issue", "term", "person")))
    led.close()
    assert FAKE_OAI not in blob
    assert FAKE_OAI not in session.session_file("s1").read_text()
    st = engine.on_session_start({"session_id": "s2", "cwd": str(d)})
    assert "secrets held" in st["context"] and "not in .env: OPENAI_API_KEY" in st["context"]
    hint = engine.on_post_tool({"session_id": "s1", "cwd": str(d), "tool_name": "Bash", "tool_input": {"command": "x"},
                                "tool_response": {"stderr": "KeyError: 'OPENAI_API_KEY'", "exit_code": 1,
                                                  "interrupted": False, "is_error": True}})
    assert "OPENAI_API_KEY" in hint["context"] and "lulu_secrets" in hint["context"]
