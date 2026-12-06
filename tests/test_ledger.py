import time

from lulu_arc.ledger import Ledger


def test_record_known_related_top(tmp_path):
    led = Ledger(path=tmp_path / "l.db")
    led.record([("file", "src/auth.ts"), ("symbol", "fetchUser")], "s1", 0)
    led.record([("file", "src/auth.ts"), ("symbol", "retryPolicy")], "s1", 1)
    led.record([("file", "README.md")], "s1", 2, now=time.time() - 30 * 86400)
    assert led.known([("file", "src/auth.ts"), ("file", "nope.py")]) == [("file", "src/auth.ts", 2)]
    rel = [v for _, v, _ in led.related([("file", "src/auth.ts")])]
    assert set(rel) == {"fetchUser", "retryPolicy"}
    top = [v for _, v, _ in led.top(4)]
    assert top[0] == "src/auth.ts" and top[-1] == "README.md"   # recency decays the old one


def test_fact_capture(tmp_path):
    led = Ledger(path=tmp_path / "l.db")
    got = led.capture_facts(["We use pnpm in this repo", "don't touch the migrations folder",
                             "should we use pnpm?", "fix the bug"], 0.5, "s1")
    kinds = sorted(k for k, _ in got)
    assert kinds == ["constraint", "decision"]
    assert len(led.facts()) == 2
    assert led.capture_facts(["We use pnpm in this repo"], 0.5, "s1") == []   # no duplicates
