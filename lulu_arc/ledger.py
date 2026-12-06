"""The entity ledger: what this developer and their agent have been talking about in this repository.

Per project (git root), SQLite at ~/.lulu/projects/<hash>/ledger.db:

    entities(kind, value, first_seen, last_seen, count, source)   files, dirs, symbols, urls, issues, people, terms
    mentions(ts, session, turn, kind, value, source)              which turn named what (co-mention = related)
    facts(id, ts, session, kind, text, active)                    decisions / constraints / preferences the user stated

Recall scores an entity by frequency x recency (half-life LEDGER_HALF_LIFE_H, default 72 h), boosted when it was
co-mentioned with something the current prompt names. Facts are captured from the user's own statements ("we use
pnpm", "don't touch the migrations", "always run ruff") - Arc reads the dialogue act, a few patterns read the form.
"""
from __future__ import annotations

import math
import os
import re
import sqlite3
import time
from pathlib import Path

from .paths import project_dir

HALF_LIFE_H = float(os.environ.get("LEDGER_HALF_LIFE_H") or 72)

FACT_PATTERNS = [
    ("constraint", r"\b(?:don'?t|do not|never|avoid|no longer)\s+(?:touch|change|modify|edit|use|add|delete|remove|commit|push|rename)\b"),
    ("constraint", r"\b(?:must|always|only)\s+(?:use|run|keep|write|call|be)\b"),
    ("decision", r"\b(?:we|i)(?:'ve| have)?\s+(?:decided|chose|picked|agreed|switched|moved)\b"),
    ("decision", r"\b(?:we|this (?:repo|project|codebase))\s+(?:use|uses|runs on|is on|deploys? (?:to|on))\b"),
    ("decision", r"\buse\s+\S+\s+instead of\b"),
    ("preference", r"\b(?:i|we)\s+(?:prefer|like|want)\b.*\b(?:style|tests?|commits?|names?|naming|format|types?)\b"),
    ("preference", r"\bfrom now on\b|\bgoing forward\b|\bremember (?:that|to)\b|\bin (?:this|the) (?:repo|project),"),
]
RE_FACTS = [(k, re.compile(p, re.I)) for k, p in FACT_PATTERNS]
SCHEMA = """
create table if not exists entities(kind text, value text, first_seen real, last_seen real, count integer,
    source text, primary key(kind, value));
create table if not exists mentions(ts real, session text, turn integer, kind text, value text, source text);
create index if not exists mentions_turn on mentions(session, turn);
create index if not exists mentions_val on mentions(kind, value);
create table if not exists facts(id integer primary key autoincrement, ts real, session text, kind text, text text,
    active integer default 1, unique(text));
"""


class Ledger:
    def __init__(self, cwd: str | None = None, path: Path | None = None):
        self.path = path or project_dir(cwd) / "ledger.db"
        self.db = sqlite3.connect(str(self.path), timeout=2)
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    # -- writes ---------------------------------------------------------------------------------------------------
    def record(self, ents: list[tuple[str, str]], session: str, turn: int, source: str = "prompt",
               now: float | None = None) -> None:
        now = now or time.time()
        with self.db:
            for kind, value in ents:
                v = value.strip()[:300]
                if not v:
                    continue
                self.db.execute("insert into entities values(?,?,?,?,1,?) on conflict(kind, value) do update set "
                                "last_seen=excluded.last_seen, count=count+1", (kind, v, now, now, source))
                self.db.execute("insert into mentions values(?,?,?,?,?,?)", (now, session, turn, kind, v, source))

    def capture_facts(self, sentences: list[str], arc_inform: float, session: str, now: float | None = None) -> list:
        """Store the user's stated decisions / constraints / preferences: declarative sentences (questions are
        skipped) that match a fact pattern. `arc_inform` is kept for the caller's gating (a turn Arc reads as a
        question asks; it does not state)."""
        now, out = now or time.time(), []
        with self.db:
            for s in sentences:
                s2 = s.strip()
                if len(s2) < 8 or len(s2) > 300 or s2.endswith("?"):
                    continue
                for kind, rx in RE_FACTS:
                    if rx.search(s2):
                        cur = self.db.execute("insert or ignore into facts(ts, session, kind, text) values(?,?,?,?)",
                                              (now, session, kind, s2))
                        if cur.rowcount:
                            out.append((kind, s2))
                        break
        return out

    def drop_fact(self, fact_id: int) -> None:
        with self.db:
            self.db.execute("update facts set active=0 where id=?", (fact_id,))

    # -- reads ----------------------------------------------------------------------------------------------------
    def _score(self, count: int, last_seen: float, now: float) -> float:
        age_h = max(0.0, (now - last_seen) / 3600)
        return math.log1p(count) * 0.5 ** (age_h / HALF_LIFE_H)

    def known(self, ents: list[tuple[str, str]]) -> list[tuple[str, str, int]]:
        """The prompt's entities already in the ledger: (kind, value, count)."""
        out = []
        for kind, value in ents:
            r = self.db.execute("select count from entities where kind=? and value=?", (kind, value)).fetchone()
            if r:
                out.append((kind, value, r[0]))
        return out

    def related(self, ents: list[tuple[str, str]], k: int = 6, now: float | None = None) -> list[tuple[str, str, float]]:
        """Entities co-mentioned (same turn) with the prompt's entities, best first, excluding the prompt's own."""
        now = now or time.time()
        if not ents:
            return []
        own = {(a, b) for a, b in ents}
        q = ("select m2.kind, m2.value, count(*), max(m2.ts) from mentions m1 join mentions m2 "
             "on m1.session=m2.session and m1.turn=m2.turn where m1.kind=? and m1.value=? group by m2.kind, m2.value")
        agg: dict = {}
        for kind, value in ents:
            for k2, v2, c, ts in self.db.execute(q, (kind, value)):
                if (k2, v2) in own:
                    continue
                agg[(k2, v2)] = agg.get((k2, v2), 0.0) + self._score(c, ts, now)
        return sorted(((a, b, s) for (a, b), s in agg.items()), key=lambda x: -x[2])[:k]

    def top(self, k: int = 8, kinds: tuple[str, ...] = ("file", "symbol", "dir", "issue"),
            now: float | None = None) -> list[tuple[str, str, float]]:
        now = now or time.time()
        qs = ",".join("?" * len(kinds))
        rows = self.db.execute(f"select kind, value, count, last_seen from entities where kind in ({qs})", kinds)
        scored = [(a, b, self._score(c, t, now)) for a, b, c, t in rows]
        return sorted(scored, key=lambda x: -x[2])[:k]

    def facts(self, k: int = 5) -> list[tuple[int, str, str]]:
        return list(self.db.execute("select id, kind, text from facts where active=1 order by ts desc limit ?", (k,)))

    def search(self, query: str, k: int = 10) -> list[tuple[str, str, int]]:
        like = f"%{query}%"
        return list(self.db.execute("select kind, value, count from entities where value like ? "
                                    "order by count desc, last_seen desc limit ?", (like, k)))
