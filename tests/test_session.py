from lulu_arc import session
from lulu_arc.signals import extract


def _st(act, files=(), n_asks=1, items=None, errors=0, tools=2):
    return {"turn": {"turn_id": "t1", "index": 0, "act": act, "files": list(files), "n_asks": n_asks,
                     "errors": errors, "tools": tools}, "checklist": items or []}


def test_correction_penalizes_previous():
    out = session.label_previous(_st("DIRECT"), "no that's wrong, revert it", extract("no that's wrong, revert it"),
                                 "correction")
    assert out == [("t1", {}, -1.0, "next_correction")]
    t = "you forgot the docs, do these in parallel next time"
    out = session.label_previous(_st("DIRECT", files=["a", "b"]), t, extract(t), "correction")
    assert out == [("t1", {}, -1.0, "next_correction"), ("t1", {"act": "PARALLELIZE"}, -0.5, "asked_parallel")]


def test_go_ahead_after_clarify_labels_direct():
    out = session.label_previous(_st("CLARIFY"), "just do it", extract("just do it"), "short")
    assert out[0][1] == {"act": "DIRECT"}


def test_plan_first_and_parallel_requests():
    assert session.label_previous(_st("DIRECT"), "make a plan first", extract("make a plan first"),
                                  "plain")[0][1] == {"act": "PLAN_FIRST"}
    t = "do those in parallel next time"
    assert session.label_previous(_st("DIRECT", files=["a", "b"]), t, extract(t), "plain")[0][1] == {"act": "PARALLELIZE"}


def test_clean_turn_rewards():
    items = [{"turn": 0, "status": "verified"}, {"turn": 0, "status": "done"}]
    out = session.label_previous(_st("PLAN_FIRST", items=items), "now add docs", extract("now add docs"), "plain")
    assert out == [("t1", {"act": "PLAN_FIRST"}, 1.0, "clean_turn")]
    items[1]["status"] = "open"
    assert session.label_previous(_st("PLAN_FIRST", items=items), "now add docs", extract("now add docs"), "plain") == []
