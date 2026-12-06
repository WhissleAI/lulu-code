"""Client-injected turns (background-task notifications, system reminders) are not the user's words: no context, no
checklist, no memory, no learning."""
from lulu_arc import engine


def test_system_turns_are_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv("LULU_HOME", str(tmp_path))
    for p in ("<task-notification>\n<task-id>a1</task-id>\n- **\"We use uv, never call pip\"** was saved",
              "<system-reminder>\nAnother Claude session sent a message</system-reminder>",
              "[SYSTEM NOTIFICATION - NOT USER INPUT] agent finished"):
        assert engine.is_system_prompt(p)
        assert engine.on_prompt({"prompt": p, "session_id": "s", "cwd": str(tmp_path)}) == {"context": ""}
    assert not engine.is_system_prompt("add retries to fetchUser in src/api.ts")
