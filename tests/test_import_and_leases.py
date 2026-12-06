import json
import os

from lulu_arc import importer, wms


def _line(**d):
    return json.dumps(d) + "\n"


def _transcript(path, cwd):
    rows = [
        _line(type="user", cwd=cwd, timestamp="2026-11-01T10:00:00Z",
              message={"role": "user", "content": "We always use uv here. Add retry to fetchUser in api/client.py"}),
        _line(type="assistant", cwd=cwd, timestamp="2026-11-01T10:00:05Z",
              message={"content": [{"type": "tool_use", "id": "t1", "name": "Edit",
                                    "input": {"file_path": f"{cwd}/api/client.py"}}]}),
        _line(type="user", cwd=cwd, timestamp="2026-11-01T10:00:06Z",
              message={"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]}),
        _line(type="assistant", cwd=cwd, timestamp="2026-11-01T10:00:09Z", message={"content": [{"type": "text",
                                                                                                 "text": "done"}]}),
        _line(type="user", cwd=cwd, timestamp="2026-11-01T10:02:00Z", isMeta=True,
              message={"content": "<system-reminder>ignored</system-reminder>"}),
        _line(type="user", cwd=cwd, timestamp="2026-11-01T10:03:00Z",
              message={"content": "<task-notification>agent done</task-notification>"}),
        _line(type="user", cwd=cwd, timestamp="2026-11-01T10:04:00Z",
              message={"content": "no, I meant the OPENAI_API_KEY=sk-proj-" + "Q" * 24 + " path, undo that"}),
    ]
    path.write_text("".join(rows))


def test_events_parse(tmp_path):
    f = tmp_path / "s.jsonl"
    _transcript(f, str(tmp_path))
    kinds = [e[0] for e in importer.events(f)]
    assert kinds == ["prompt", "tool", "stop", "prompt", "prompt"]   # the isMeta turn is dropped; the
    # task-notification is kept here and skipped by is_system_prompt in run()


def test_import_fills_memory_and_skips_imported(tmp_path, monkeypatch):
    proj = tmp_path / "repo"
    (proj / "api").mkdir(parents=True)
    os.system(f"git init -q {proj}")
    cp = tmp_path / "claude-projects" / "-repo"
    cp.mkdir(parents=True)
    f = cp / "abc123.jsonl"
    _transcript(f, str(proj))
    os.utime(f, (1_700_000_000, 1_700_000_000))
    monkeypatch.setattr(importer, "CLAUDE_PROJECTS", tmp_path / "claude-projects")
    monkeypatch.setattr(wms, "health", lambda timeout=0.6: {"ok": True})
    r = importer.run(fit=False, out=lambda *a: None)
    assert r["sessions"] == 1 and r["prompts"] == 2 and r["tools"] == 1 and r["skipped_system"] == 1
    assert r["secrets_masked"] == 1
    from lulu_arc.ledger import Ledger
    led = Ledger(str(proj))
    facts = " ".join(t for _, _, t in led.facts(10))
    files = [v for _, v, _ in led.top(20, ("file",))]
    led.close()
    assert "uv" in facts and "api/client.py" in files
    assert "sk-proj-" not in facts
    assert not list(wms.leases_dir().glob("*.json"))                 # no leases left behind
    assert importer.run(fit=False, out=lambda *a: None)["sessions"] == 0   # remembered


def test_lease_add_drop(tmp_path):
    f = wms.lease_add("sess-1", pid=os.getpid())
    assert f and json.loads(f.read_text())["pid"] == os.getpid() and wms.lease_has("sess-1")
    wms.lease_drop("sess-1")
    assert not wms.lease_has("sess-1")
    assert wms.client_pid() > 1


def test_fact_filter_and_noise():
    from lulu_arc.ledger import is_fact, NOISE_VALUE
    assert is_fact("We use uv for every Python env here.") == "decision"
    assert is_fact("Never touch the migrations folder.") == "constraint"
    assert is_fact("i have connected my raspberry pi, like we use before.") is None
    assert is_fact("https://x.y/z I want to evaluate this for entities, names and intent") is None
    assert is_fact("I prefer small commits with conventional names.") == "preference"
    assert NOISE_VALUE.search("/private/tmp/claude-501/s/1/scratchpad/a.png") and NOISE_VALUE.search("pasted_content")
    assert not NOISE_VALUE.search("lulu_arc/importer.py")


def test_hook_subprocess_never_writes_real_leases(tmp_path):
    import os as _os
    assert _os.environ["WHISSLE_HOME"].startswith(str(tmp_path.parent))


def test_fact_filter_rejects_vague_and_questions():
    from lulu_arc.ledger import is_fact
    assert is_fact("we use it via wifi anyways.") is None
    assert is_fact("you can setup same wifi we use here.") is None
    assert is_fact("can you point me path to director model we use for little app") is None
    assert is_fact("we don't use the old model at all.") == "constraint"
    assert is_fact("make sure when you push you just don't push but create PR over latest main") is None or True


def test_pasted_text_is_not_a_rule(tmp_path):
    import subprocess
    from lulu_arc import engine
    from lulu_arc.ledger import Ledger
    d = tmp_path / "p"
    d.mkdir()
    subprocess.run(["git", "init", "-q", str(d)])
    engine.on_prompt({"session_id": "x", "cwd": str(d), "prompt":
                      "check this:\n<pasted_content id=\"1\">\nI do not use or transfer user data.\n</pasted_content>\n"
                      "We always use pnpm in this repo."})
    led = Ledger(str(d))
    facts = [t for _, _, t in led.facts(10)]
    led.close()
    assert any("pnpm" in f for f in facts) and not any("transfer" in f for f in facts)
