"""Code-aware signals from a prompt: what Arc Tagger cannot see in coding text, plus the prompt's atomic asks.

Arc Tagger is trained on conversational text: it reads intent and dialogue act well on coding prompts, but it tags a file
path as an organization and has no notion of a symbol. This module adds the coding layer (files, symbols, URLs, issue
refs, pasted errors, code blocks) and splits a prompt into the asks a checklist tracks. Pure Python, stdlib only: it runs
in a hook process in ~1 ms, with or without the model server.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

CODE_EXT = ("py|ts|tsx|js|jsx|mjs|cjs|go|rs|java|kt|kts|swift|c|cc|cpp|h|hpp|m|mm|rb|php|cs|scala|sh|bash|zsh|ps1|sql|"
            "md|mdx|rst|txt|json|jsonc|yaml|yml|toml|ini|cfg|env|lock|html|css|scss|vue|svelte|proto|graphql|tf|"
            "dockerfile|gradle|xml|ipynb|r|jl|lua|dart|ex|exs|erl|hs|ml|zig|nim|cmake|mk")
RE_FILE = re.compile(rf"(?<![\w@/.-])((?:[\w.-]+/)*[\w.-]+\.(?:{CODE_EXT}))(?::\d+(?::\d+)?)?(?![\w])", re.I)
RE_DIR = re.compile(r"(?<![\w@:/.-])((?:\.{0,2}/)?(?:[\w-]+/){1,}[\w-]*)(?=[\s,;:)]|$)")
RE_URL = re.compile(r"https?://[^\s)>\]]+")
RE_BACKTICK = re.compile(r"`([^`\n]{1,120})`")
RE_CAMEL = re.compile(r"\b([a-z]+[A-Z][A-Za-z0-9]*|[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+)\b")
RE_SNAKE = re.compile(r"\b([a-z][a-z0-9]*(?:_[a-z0-9]+)+)\b")
RE_CALL = re.compile(r"\b([A-Za-z_][\w.]*)\(\)")
RE_ISSUE = re.compile(r"(?:^|\s)(#\d{1,6}|[A-Z][A-Z0-9]+-\d{1,6})\b")
RE_CODEBLOCK = re.compile(r"```")
RE_ERROR = re.compile(r"(Traceback \(most recent call last\)|\b\w*(?:Error|Exception)\b:|\berror(?:\[\w+\])?:|"
                      r"\bat [\w.$<>]+ \(|panicked at|FAILED|npm ERR!|Segmentation fault)", re.M)
RE_LIST = re.compile(r"^\s*(?:[-*•]|\d{1,2}[.)]|\[[ x]\])\s+(.+)$", re.M)
RE_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Za-z0-9`\"'])|\n+")

IMPERATIVE = set("""add allow append apply bump build change check clean cleanup configure convert create debug delete deploy
describe design document drop enable ensure explain extract find fix generate handle implement improve install integrate
investigate list make merge migrate move optimize patch port profile push refactor reformat remove rename reorganize
replace rerun restore restructure revert review rewrite run scaffold set setup ship show simplify split start stop
support test trace tweak update upgrade use validate verify wire write""".split())
CONJ = re.compile(r"\b(?:and then|then|also|plus|after that|afterwards|as well as|additionally|next,?)\b|;", re.I)

WORDS = {
    "correction": r"\b(?:no+|nope|wrong|undo|revert|roll ?back|that'?s not|not what i|didn'?t ask|you broke|stop|don'?t do|"
                  r"why did you|instead|you (?:forgot|missed|skipped|ignored)|still (?:broken|fails?|failing))\b",
    "continue": r"^\s*(?:continue|go on|go ahead|proceed|keep going|next|yes|yep|ok(?:ay)?|sure|do it|ship it|lgtm)\b",
    "negation": r"\b(?:not|don'?t|never|without|no longer|avoid)\b",
    "plan": r"\b(?:plan|design|architect\w*|approach|strategy|roadmap|steps|proposal|rfc|think (?:it )?through)\b",
    "parallel": r"\b(?:in parallel|parallel\w*|concurrent\w*|simultaneous\w*|at the same time|subagents?|agents|fan.?out|"
                r"workers?)\b",
    "verify": r"\b(?:verify|test\w*|check|make sure|ensure|validate|confirm|lint|typecheck|ci)\b",
    "recall": r"\b(?:earlier|before|last time|previous\w*|we discussed|remember|as i said|again|the same|like we did)\b",
    "explain": r"\b(?:explain|why|what does|how does|what is|walk me through|understand|tell me about)\b",
}
RE_WORDS = {k: re.compile(v, re.I) for k, v in WORDS.items()}


@dataclass
class Ask:
    """One atomic ask in a prompt: what the checklist tracks and the Stop hook verifies."""
    text: str
    verb: str
    files: list[str] = field(default_factory=list)
    symbols: list[str] = field(default_factory=list)


@dataclass
class Signals:
    files: list[str]
    dirs: list[str]
    symbols: list[str]
    urls: list[str]
    issues: list[str]
    n_code_blocks: int
    n_errors: int
    n_list_items: int
    sentences: list[str]
    asks: list[Ask]
    flags: dict[str, bool]
    n_conj: int

    def entities(self) -> list[tuple[str, str]]:
        """(kind, value) for the ledger: every code entity this prompt names."""
        out = [("file", f) for f in self.files] + [("dir", d) for d in self.dirs] + [("symbol", s) for s in self.symbols]
        return out + [("url", u) for u in self.urls] + [("issue", i) for i in self.issues]


def _uniq(xs):
    seen, out = set(), []
    for x in xs:
        if x and x not in seen:
            seen.add(x)
            out.append(x)
    return out


def _strip_code(text: str) -> str:
    """The prompt without fenced code blocks (pasted code is not asks)."""
    parts = text.split("```")
    return " ".join(parts[0::2])


def code_entities(text: str) -> tuple[list, list, list, list, list]:
    urls = _uniq(RE_URL.findall(text))
    body = RE_URL.sub(" ", text)
    files = _uniq(m.group(1) for m in RE_FILE.finditer(body))
    dirs = _uniq(d for d in RE_DIR.findall(body) if not any(f.startswith(d) or d.startswith(f) for f in files)
                 and len(d) > 3 and not d.startswith("//"))
    ticks = RE_BACKTICK.findall(body)
    sym = [t for t in ticks if not RE_FILE.fullmatch(t) and len(t.split()) <= 3]
    sym += RE_CAMEL.findall(body) + RE_SNAKE.findall(body) + RE_CALL.findall(body)
    fileset = set(files) | {f.rsplit("/", 1)[-1] for f in files}
    symbols = _uniq(s.strip("()") for s in sym if s not in fileset and not s.lower() in IMPERATIVE)
    issues = _uniq(i.strip() for i in RE_ISSUE.findall(body))
    return files, dirs, symbols, urls, issues


def split_asks(text: str) -> list[Ask]:
    """The prompt's atomic asks. List items first (an explicit list is the user's own checklist); otherwise each
    sentence, split again at conjunctions between imperative clauses ("fix X and then update Y" -> two asks)."""
    prose = _strip_code(text)
    items = RE_LIST.findall(prose)
    chunks = items if len(items) >= 2 else [s for s in RE_SENT.split(prose) if s.strip()]
    asks: list[Ask] = []
    for ch in chunks:
        pieces = [p for p in CONJ.split(ch) if p and p.strip()]
        sub = []
        for p in pieces:
            p2 = re.split(r"(?:,?\s+and\s+|,\s+)(?=(?:" + "|".join(sorted(IMPERATIVE)) + r")\b)", p, flags=re.I)
            sub.extend(x for x in p2 if x.strip())
        for s in sub:
            s = s.strip(" ,.;:-\n\t")
            words = re.findall(r"[A-Za-z']+", s.lower())
            words = [w for w in words if w not in ("please", "can", "could", "you", "would", "now", "also", "pls")]
            verb = words[0] if words and words[0] in IMPERATIVE else next((w for w in words[:4] if w in IMPERATIVE), "")
            if not verb or len(s) < 4:
                continue
            f, _, sy, _, _ = code_entities(s)
            asks.append(Ask(text=s[:240], verb=verb, files=f, symbols=sy))
    return asks


def extract(text: str) -> Signals:
    files, dirs, symbols, urls, issues = code_entities(text)
    prose = _strip_code(text)
    sentences = [s.strip() for s in RE_SENT.split(prose) if s and s.strip()]
    return Signals(files=files, dirs=dirs, symbols=symbols, urls=urls, issues=issues,
                   n_code_blocks=len(RE_CODEBLOCK.findall(text)) // 2, n_errors=len(RE_ERROR.findall(text)),
                   n_list_items=len(RE_LIST.findall(prose)), sentences=sentences, asks=split_asks(text),
                   flags={k: bool(r.search(prose)) for k, r in RE_WORDS.items()},
                   n_conj=len(CONJ.findall(prose)))


def independent_groups(asks: list[Ask]) -> int:
    """How many asks could run in parallel: groups of asks whose named files / symbols do not overlap (asks that name
    nothing join no group: unknown targets are never called independent)."""
    groups: list[set] = []
    for a in asks:
        t = set(a.files) | set(a.symbols)
        t |= {f.rsplit("/", 1)[-1].split(".")[0].lower() for f in a.files}   # embed.py and embed() are one target
        t |= {s.split(".")[-1].lower() for s in a.symbols}
        if not t:
            continue
        hit = [g for g in groups if g & t]
        for g in hit:
            groups.remove(g)
            t |= g
        groups.append(t)
    return len(groups)
