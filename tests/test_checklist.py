from lulu_arc import checklist
from lulu_arc.signals import split_asks


def _state(text, act="DIRECT"):
    st = {"turn_index": 0, "turn": {"act": act}, "checklist": []}
    checklist.add_items(st, split_asks(text), 0)
    return st


def test_edit_marks_done_and_passing_test_verifies():
    st = _state("fix the parser in src/parse.py and add a retry to fetchUser")
    assert [i["status"] for i in st["checklist"]] == ["open", "open"]
    checklist.evidence(st, "Edit", {"file_path": "/repo/src/parse.py", "new_string": "x"}, {"success": True})
    assert st["checklist"][0]["status"] == "done"
    checklist.evidence(st, "Edit", {"file_path": "/repo/api.ts", "new_string": "async function fetchUser() {retry}"}, {})
    assert st["checklist"][1]["status"] == "done"
    checklist.evidence(st, "Bash", {"command": "pytest -q"}, {"stdout": "5 passed", "exit_code": 0})
    assert all(i["status"] == "verified" for i in st["checklist"])


def test_symbol_satisfied_by_edit_of_its_module():
    st = _state("add a batch size limit to embed()")
    checklist.evidence(st, "Edit", {"file_path": "/r/whissle_model_server/embed.py", "new_string": "MAX_BATCH = 64"}, {})
    assert st["checklist"][0]["status"] == "done"


def test_failed_test_does_not_verify():
    st = _state("fix the parser in src/parse.py")
    checklist.evidence(st, "Edit", {"file_path": "src/parse.py"}, {})
    checklist.evidence(st, "Bash", {"command": "pytest"}, {"stdout": "1 failed, 4 passed"})
    assert st["checklist"][0]["status"] == "done"


def test_run_ask_satisfied_by_command():
    st = _state("run the migrations")
    checklist.evidence(st, "Bash", {"command": "alembic upgrade head  # migrations"}, {"exit_code": 0})
    assert st["checklist"][0]["status"] == "verified"


def test_stop_blocks_once_and_respects_active_flag():
    st = _state("fix the parser in src/parse.py and update docs/API.md")
    reason, missing = checklist.stop_decision(st, stop_hook_active=True)
    assert reason is None and len(missing) == 2
    reason, missing = checklist.stop_decision(st, stop_hook_active=False)
    assert reason and "c1)" in reason
    reason2, _ = checklist.stop_decision(st, stop_hook_active=False)
    assert reason2 is None   # never twice in one turn


def test_stop_skips_after_explain_and_off_mode(monkeypatch):
    st = _state("update docs/API.md", act="EXPLAIN")
    assert checklist.stop_decision(st, False)[0] is None
    st = _state("update docs/API.md")
    monkeypatch.setenv("LULU_VERIFY", "off")
    assert checklist.stop_decision(st, False)[0] is None


def test_read_only_asks_never_block():
    st = _state("explain the parser in src/parse.py")
    assert checklist.stop_decision(st, False) == (None, [])
