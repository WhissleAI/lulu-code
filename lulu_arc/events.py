"""Prompt / tool / stop -> director events (the lulu-code feature spec in whissle-model-server apps/lulu-code.json),
and the rules decision that the learned director starts from (it imitates these first, then learns past them from
outcomes).

ONE definition: the hooks call these at runtime and the training recipe's synthetic bootstrap calls the same functions,
so a feature means the same thing in training and in use.
"""
from __future__ import annotations

import re

from .signals import RE_CODEBLOCK, RE_ERROR, SELF_CONTAINED, VAGUE_OBJ, Signals, _object_words, extract, independent_groups

ACTS = ["DIRECT", "PLAN_FIRST", "PARALLELIZE", "CLARIFY", "EXPLAIN", "CORRECT", "CONTINUE"]
NEEDS = ["recall_memory", "rag_context", "checklist", "verify", "tests"]
NEG_EMOTIONS = {"ANGRY", "SAD", "FEARFUL", "DISGUSTED"}
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit", "edit", "write", "patch"}
PII_TYPES = ("safety.pii.private_name", "safety.pii.private_contact", "safety.pii.hard", "safety.pii.secret",
             "safety.pii.credential", "safety.pii.financial", "safety.pii.gov_id")
RE_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_'-]*")
STOP = set("the a an to of in on for and or is it this that with be are was as at by from i you we me my our your "
           "can could would please just".split())


def arc_read(tag: dict | None) -> dict:
    """Arc Tagger JSON -> the few numbers the director reads (fail open: zeros without a tag)."""
    out = {"command": 0.0, "question": 0.0, "inform": 0.0, "complete": 0.0, "persons": [], "numbers": 0, "pii": [],
           "entities": []}
    if not tag:
        return out
    for u in tag.get("utterances") or []:
        for a in u.get("act") or []:
            if a.get("tag") == "discourse.act.command_request":
                out["command"] = max(out["command"], a.get("p", 0))
            elif a.get("tag") == "discourse.act.question":
                out["question"] = max(out["question"], a.get("p", 0))
            elif a.get("tag") == "discourse.act.statement":
                out["inform"] = max(out["inform"], a.get("p", 0))
    for e in tag.get("events") or []:
        if "command_complete" in str(e.get("type", "")):
            out["complete"] = max(out["complete"], float(e.get("score", e.get("p", 1.0)) or 1.0))
    for s in tag.get("spans") or []:
        ty, tx = s.get("type", ""), s.get("text", "")
        if ty == "entity.mention.person":
            out["persons"].append(tx)
        if s.get("family") == "number" or ty.startswith("number"):
            out["numbers"] += 1
        if ty.startswith(PII_TYPES) and ("/" not in tx and "." not in tx):   # Arc reads paths as contacts: skip them
            out["pii"].append((s.get("start"), s.get("end"), tx))
        if s.get("family") == "entity" and ty.startswith("entity.mention") and ty != "entity.mention.person":
            if "/" not in tx and "." not in tx:
                out["entities"].append(tx)
    return out


def redact(text: str, arc: dict) -> str:
    """The prompt with Arc's private-name / contact / secret spans masked: what is ever written to a log."""
    for _, _, tx in arc.get("pii") or []:
        if tx:
            text = text.replace(tx, "<pii>")
    from lulu_arc.secrets import mask
    return re.sub(r"\b(?:sk|pk|ghp|gho|xox[abp]|wh|AKIA)[-_A-Za-z0-9]{12,}\b", "<secret>",
                  re.sub(r"<secret:[A-Z0-9_]+>", "<secret>", mask(text)))


def tokens_of(text: str) -> list[str]:
    return [t.lower() for t in RE_TOKEN.findall(text) if t.lower() not in STOP and len(t) > 1][:64]


def situation(sig: Signals, n_words: int, arc: dict) -> str:
    if sig.flags["correction"] and n_words <= 40:
        return "correction"
    if len(sig.asks) >= 2:
        return "multi"
    if arc["question"] >= 0.6 or (sig.sentences and sig.sentences[-1].endswith("?")):
        return "question"
    if n_words < 5:
        return "short"
    return "plain"


def asks_question(sig: Signals) -> bool:
    """The user asks something ("can it resume our sessions?", "do we need docker? it should work without")."""
    return any(x.rstrip().endswith("?") for x in sig.sentences)


def vague(asks) -> bool:
    """Too little to act on: no ask, or every ask is a verb on a pronoun / vague word ("fix it", "make it better").
    A self-contained verb ("commit and push") is never vague."""
    if not asks:
        return True
    for a in asks:
        obj = [w for w in _object_words(a.text, a.verb) if w not in VAGUE_OBJ]
        if a.verb in SELF_CONTAINED or obj or a.files or a.symbols:
            return False
    return True


def rules(sig: Signals, n_words: int, arc: dict, turn_index: int, known_hits: int,
          pasted: bool = False) -> tuple[str, dict]:
    """The rules director: (act, needs). Transparent, the fallback on every turn the model does not take. `pasted`:
    the prompt carries pasted material (an error, a log, code), which is what a short "fix this" is about."""
    asks, ind = sig.asks, independent_groups(sig.asks)
    named = bool(sig.files or sig.symbols or sig.urls or sig.issues)
    if turn_index > 0 and sig.flags["correction"] and n_words <= 40:
        act = "CORRECT"
    elif turn_index > 0 and sig.flags["continue"] and n_words <= 6:
        act = "CONTINUE"
    elif (arc["question"] >= 0.6 or sig.flags["explain"] or asks_question(sig)) and not asks:
        act = "EXPLAIN"
    elif n_words <= 4 and not named and not known_hits and turn_index == 0 and vague(asks) and not pasted:
        act = "CLARIFY"
    elif ind >= 3 or (sig.flags["parallel"] and len(asks) >= 2):
        act = "PARALLELIZE"
    elif len(asks) >= 3 or sig.flags["plan"] or n_words > 150:
        act = "PLAN_FIRST"
    else:
        act = "DIRECT"
    needs = {
        "recall_memory": sig.flags["recall"] or (known_hits > 0 and not named),
        "rag_context": (not sig.files and bool(sig.symbols)) or act == "EXPLAIN",
        "checklist": len(asks) >= 2,
        "verify": sig.flags["verify"] or len(asks) >= 2 or act in ("CORRECT", "PARALLELIZE"),
        "tests": bool(re.search(r"\btests?\b|\bpytest\b|\bjest\b|\bvitest\b", " ".join(sig.sentences), re.I)),
    }
    return act, needs


def prompt_event(text: str, tag: dict | None, st: dict, client: str = "claude-code", emotion: str = "NEUTRAL",
                 voice: bool = False, known_hits: int = 0, rag_top: float = 0.0,
                 full: str | None = None) -> tuple[dict, dict]:
    """(event for the director, info for the hook: signals, rules act/needs, redacted text). `st` is the session state
    (turn_index, secs_since_prev, prev_* counters, prev_act, open/verified items), kept by the caller. `text` is the
    user's own words; `full` the whole prompt with pasted material (only its size, code blocks and errors count)."""
    full = text if full is None else full
    sig = extract(text)
    arc = arc_read(tag)
    n_words = len(text.split())
    known = known_hits
    ents = sig.entities()
    act, needs = rules(sig, n_words, arc, st.get("turn_index", 0), known, pasted=len(full) > len(text) + 20)
    sit = situation(sig, n_words, arc)
    clean = redact(text, arc)
    ev = {
        "kind": "user_prompt", "decide": True, "situation": sit, "rules_act": act,
        "num": {
            "n_words": n_words, "n_chars": len(full), "n_sentences": len(sig.sentences), "n_lines": full.count("\n") + 1,
            "n_list_items": sig.n_list_items, "n_imperatives": len(sig.asks), "n_questions": text.count("?"),
            "n_conj": sig.n_conj, "n_file_refs": len(sig.files), "n_symbol_refs": len(sig.symbols),
            "n_urls": len(sig.urls), "n_code_blocks": len(RE_CODEBLOCK.findall(full)) // 2,
            "n_errors_pasted": len(RE_ERROR.findall(full)),
            "n_entities": len(ents) + len(arc["entities"]), "n_entities_known": known,
            "n_entities_new": max(0, len(ents) - known), "n_persons": len(arc["persons"]), "n_numbers": arc["numbers"],
            "n_pii": len(arc["pii"]), "arc_command": arc["command"], "arc_question": arc["question"],
            "arc_inform": arc["inform"], "arc_complete": arc["complete"],
            "has_correction": int(sig.flags["correction"]), "has_continue": int(sig.flags["continue"]),
            "has_negation": int(sig.flags["negation"]), "has_plan_word": int(sig.flags["plan"]),
            "has_parallel_word": int(sig.flags["parallel"]), "has_verify_word": int(sig.flags["verify"]),
            "has_recall_word": int(sig.flags["recall"]), "has_explain_word": int(sig.flags["explain"]),
            "turn_index": st.get("turn_index", 0), "secs_since_prev": st.get("secs_since_prev", 0),
            "prev_tool_calls": st.get("prev_tool_calls", 0), "prev_tool_errors": st.get("prev_tool_errors", 0),
            "prev_files_edited": st.get("prev_files_edited", 0), "prev_subagents": st.get("prev_subagents", 0),
            "open_items": st.get("open_items", 0), "verified_items": st.get("verified_items", 0),
            "rag_top": rag_top, "ledger_hits": known, "voice": int(voice),
            "emotion_neg": int(emotion in NEG_EMOTIONS), "n_independent": independent_groups(sig.asks),
        },
        "cats": {"prev_act": st.get("prev_act"), "client": client, "emotion": emotion, "situation": sit},
        "tokens": tokens_of(clean),
    }
    return ev, {"signals": sig, "arc": arc, "act": act, "needs": needs, "clean": clean, "situation": sit}


def tool_event(tool: str, ok: bool, files: list[str]) -> dict:
    return {"kind": "tool_result", "decide": False,
            "num": {"tool_ok": int(ok), "tool_is_edit": int(tool in EDIT_TOOLS), "tool_is_bash": int(tool == "Bash"),
                    "tool_is_read": int(tool in ("Read", "Grep", "Glob")), "tool_is_task": int(tool in ("Task", "Agent")),
                    "n_files_in_turn": len(files)},
            "cats": {"tool": tool}, "tokens": [tool.lower()]}


def stop_event(open_items: int, verified: int, missing: int) -> dict:
    return {"kind": "stop", "decide": False,
            "num": {"open_items": open_items, "verified_items": verified, "verify_missing": missing}, "tokens": []}
