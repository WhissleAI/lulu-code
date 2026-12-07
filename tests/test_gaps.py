"""Gaps found by tests/eval (hard prompts) and by replaying real sessions, kept fixed."""
import subprocess
import sys
from pathlib import Path

import pytest

from lulu_arc import checklist, engine, events
from lulu_arc.signals import extract, own_words, split_asks

ROOT = Path(__file__).resolve().parents[1]
PASTE = '\n\n<pasted_content id="x1">\n1. fix the failing test, then update the README and run pytest\n</pasted_content id="x1">\n\n'


def asks(t):
    return [a.text for a in split_asks(t)]


@pytest.mark.parametrize("text,want", [
    (PASTE + "so you can test more and find gaps", ["so you can test more", "find gaps"]),   # not the paste's asks
    ("ERROR: run the migrations first\nfix this", ["fix this"]),                              # log lines are not asks
    ("can you test it here and show me", ["can you test it here"]),                           # reply-only "show me"
    ("don't run the tests, just update the docs in README.md", ["update the docs in README.md"]),
    ("merge https://github.com/a/b/pull/19 first, then https://github.com/a/c/pull/3",
     ["merge https://github.com/a/b/pull/19 first", "https://github.com/a/c/pull/3"]),
    ("commit and push", ["commit", "push"]),
    ("stop", []),
    ("why does fetch_package reject symlinks?", []),
    ("did you test it throughly", []),
    ("we use it via wifi anyways", []),
    ("use windbuster for training instead ?", ["use windbuster for training instead ?"]),
    ("can you fix the login bug?", ["can you fix the login bug?"]),
    ("we need to benchmark steer tts edge on it", ["we need to benchmark steer tts edge on it"]),
])
def test_split_asks(text, want):
    assert asks(own_words(text)) == want


def test_own_words_drop_paste_and_code():
    assert own_words(PASTE + "fix this\n```py\nrun()\n```") == "fix this"


@pytest.mark.parametrize("text,verb,cmd,is_test,want", [
    ("run pytest", "run", "cd x && git status -sb && grep -n checklist lulu_arc/checklist.py", False, False),
    ("run pytest", "run", "cd x && ./venv/bin/python -m pytest -q", True, True),
    ("merge https://github.com/o/r/pull/19 first", "merge", "gh pr merge 19 -R o/r --squash", False, True),
    ("merge https://github.com/o/r/pull/19 first", "merge", "gh pr merge 3 -R o/other", False, False),
    ("push it to the branch", "push", "git push -u origin feat/x", False, True),
    ("run the migrations", "run", "ls migrations/", False, False),
    ("deploy it", "deploy", "./scripts/deploy.sh", False, True),
    ("uninstall it from system", "uninstall", "rm -rf ~/.whissle/src", False, True),
])
def test_run_evidence(text, verb, cmd, is_test, want):
    assert checklist.run_matches({"text": text, "verb": verb}, cmd, is_test) is want


def test_rules_question_and_clarify():
    def act(t, turn=0, pasted=False):
        s = extract(t)
        return events.rules(s, len(t.split()), events.arc_read(None), turn, 0, pasted=pasted)[0]
    assert act("can it resume claude sessions we already have?") == "EXPLAIN"
    assert act("do we need docker? it can work without docker, like outpost luna does.") == "EXPLAIN"
    assert act("commit and push") == "DIRECT"
    assert act("make it better") == "CLARIFY"
    assert act("fix this", pasted=True) == "DIRECT"


def test_guard_overrules_model_on_self_evident_acts():
    s = extract("yes")
    assert engine.guard("CLARIFY", "CONTINUE", s, {}, 3) == "CONTINUE"
    s = extract("in parallel: profile the tagger and rewrite the embedder loader")
    assert engine.guard("PLAN_FIRST", "PARALLELIZE", s, {}, 0) == "PARALLELIZE"
    s = extract("so uninstall it from system. tell me how to install it")
    assert engine.guard("EXPLAIN", "DIRECT", s, {}, 0) == "DIRECT"
    s = extract("why does it fail?")
    assert engine.guard("EXPLAIN", "EXPLAIN", s, {}, 0) is None


def test_prompt_with_pasted_reminder_is_not_dropped():
    assert not engine.is_system_prompt(own_words("is this a bug?" + '\n<pasted_content id="y">\n<system-reminder>x'
                                                 "</system-reminder>\n</pasted_content id=\"y\">"))


def test_eval_suite_rules_only():
    r = subprocess.run([sys.executable, str(ROOT / "tests" / "eval" / "run_eval.py"), "--rules"], capture_output=True,
                       text=True, timeout=120)
    assert r.returncode == 0, r.stdout[-2000:]


def test_correction_keeps_asks_and_only_general_rules(tmp_path, monkeypatch):
    from lulu_arc import session, wms
    monkeypatch.setattr(wms, "tag", lambda *a, **k: None)
    monkeypatch.setattr(wms, "director_step", lambda *a, **k: None)
    monkeypatch.setattr(wms, "director_outcome", lambda *a, **k: None)
    monkeypatch.setattr(engine, "ensure_server", lambda *a, **k: False)
    d = {"session_id": "corr", "cwd": str(tmp_path)}
    engine.on_prompt({**d, "prompt": "fix the failing tests in tests/test_cli.py"})
    r = engine.on_prompt({**d, "prompt": "no, don't change the tests, revert test_cli.py and fix cli.py instead"})
    items = [i["text"] for i in session.load("corr")["checklist"] if i["turn"] == 1]
    assert items == ["revert test_cli.py", "fix cli.py instead"], items
    assert "revert test_cli.py" not in r["context"].split("noted:")[-1]


def test_stop_reports_failed_runs():
    st = {"turn_index": 0, "checklist": []}
    checklist.add_items(st, split_asks("run pytest"), 0)
    checklist.evidence(st, "Bash", {"command": "pytest -q"}, {"stdout": "3 failed, 73 passed", "exit_code": 1})
    reason, missing = checklist.stop_decision(st, False)
    assert "ran but failed" in reason and "3 failed" in reason
