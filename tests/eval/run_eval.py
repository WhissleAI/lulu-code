#!/usr/bin/env python3
"""Hard-prompt evaluation for Lulu·Arc: run labelled prompts through the real prompt hook and report where the
intent, act or checklist is wrong.

    ./venv/bin/python tests/eval/run_eval.py              # all cases; uses the model server when it is up
    ./venv/bin/python tests/eval/run_eval.py --rules      # rules only (no server)
    ./venv/bin/python tests/eval/run_eval.py --json out.jsonl

Isolated: a temporary LULU_HOME and LULU_USER=lulu-eval, so the user's memory, sessions and director are untouched;
leases, keychain capture and director outcome labels are switched off. cases.jsonl doubles as a labelled evaluation
set for the director (act = the acceptable approaches for each prompt).

A case: {id, prompt, prior: [earlier prompts in the same session], act: [acceptable], n_asks: [min, max],
asks: [substrings some checklist item must contain], no_asks_with: [substrings no item may contain]}.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", type=Path, default=Path(__file__).with_name("cases.jsonl"))
    ap.add_argument("--rules", action="store_true", help="rules only: no model server")
    ap.add_argument("--json", type=Path, help="write one result per case")
    ap.add_argument("-k", default="", help="only cases whose id contains this")
    a = ap.parse_args()

    tmp = tempfile.mkdtemp(prefix="lulu-eval-")
    os.environ.update(LULU_HOME=tmp, LULU_USER="lulu-eval", LULU_SECRETS_BACKEND="file", WHISSLE_API_TOKEN="")
    from lulu_arc import engine, secrets, wms
    wms.lease_add = lambda *x, **k: None
    wms.lease_has = lambda *x, **k: True
    wms.director_outcome = lambda *x, **k: None
    engine.ensure_server = lambda *x, **k: False
    secrets.Vault.capture = lambda self, text: []
    if a.rules:
        wms.tag = lambda *x, **k: None
        wms.director_step = lambda *x, **k: None

    cases = [json.loads(x) for x in a.cases.read_text().splitlines() if x.strip()]
    cases = [c for c in cases if a.k in c["id"]]
    results, fails = [], 0
    for i, c in enumerate(cases):
        sid = f"eval-{i}-{c['id']}"
        for p in c.get("prior", []):
            engine.on_prompt({"session_id": sid, "cwd": str(ROOT), "prompt": p})
        r = engine.on_prompt({"session_id": sid, "cwd": str(ROOT), "prompt": c["prompt"]})
        from lulu_arc import session
        st = session.load(sid)
        turn = st.get("turn_index", 0)
        asks = [it["text"] for it in st.get("checklist", []) if it["turn"] == turn]
        ctx = r.get("context") or ""
        intent = ctx.split("intent=")[1].split()[0] if "intent=" in ctx else ""
        problems = []
        if c.get("act") and r.get("act") not in c["act"]:
            problems.append(f"act {r.get('act')} ({r.get('by')}) not in {c['act']}")
        lo, hi = (c.get("n_asks") or [0, 99])
        if not lo <= len(asks) <= hi:
            problems.append(f"{len(asks)} asks, expected {lo}-{hi}")
        for want in c.get("asks", []):
            if not any(want.lower() in x.lower() for x in asks):
                problems.append(f"no ask with {want!r}")
        for bad in c.get("no_asks_with", []):
            if any(bad.lower() in x.lower() for x in asks):
                problems.append(f"ask from {bad!r}")
        fails += bool(problems)
        res = {"id": c["id"], "ok": not problems, "act": r.get("act"), "by": r.get("by"), "p": r.get("p"),
               "intent": intent, "situation": r.get("situation"), "asks": asks, "problems": problems,
               "expected_act": c.get("act")}
        results.append(res)
        mark = "ok  " if not problems else "FAIL"
        print(f"{mark} {c['id']:<26} act={str(r.get('act')):<11} by={r.get('by') or '-':<5} intent={intent:<9} "
              f"asks={len(asks)}" + (f"   <- {'; '.join(problems)}" if problems else ""))
        if problems and asks:
            print("     asks: " + " | ".join(x[:70] for x in asks))
    print(f"\n{len(cases) - fails}/{len(cases)} passed")
    if a.json:
        a.json.write_text("".join(json.dumps(x) + "\n" for x in results))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
