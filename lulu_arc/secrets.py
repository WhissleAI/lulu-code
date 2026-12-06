"""Project secrets: keys the user pastes while coding are caught, kept in the OS keychain, and written back into the
project's .env when it runs, so the user never pastes the same key twice and the model never has to retype it.

    capture  on_prompt: `OPENAI_API_KEY=sk-...`, `export STRIPE_SECRET_KEY=...`, or a bare known-format key
             ("my anthropic key is sk-ant-...") -> stored under this project, value masked everywhere Lulu writes
             (ledger, checklist, director logs, session files)
    store    macOS: the login Keychain (service "lulu-code", account "<project-id>:<NAME>"); elsewhere a 0600 file
             under ~/.lulu/projects/<id>/. An index of NAMES only (never values) sits next to the ledger.
    apply    `lulu_secrets` MCP tool / `lulu-arc secrets apply`: writes held keys that are missing from .env (or the
             file named), keeps every existing line, chmod 600, and adds the file to .gitignore. Returns names only:
             values never pass through the model's context.
    hint     SessionStart lists held names that the project's .env.example needs but .env lacks; PostToolUse spots a
             failed command naming a held key ("OPENAI_API_KEY not set") and says to apply it.

Nothing here leaves the machine. Caveat: a key typed into the prompt has already been sent to the model provider
with that prompt; Lulu cannot unsend it, only stop it from being written anywhere else.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from . import paths

SERVICE = "lulu-code"
NAME_RE = r"[A-Z][A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|PWD|CREDENTIALS?|DSN|PAT)"
ASSIGN = re.compile(rf"(?:^|[\s;`'\"(])(?:export\s+)?({NAME_RE})\s*[=:]\s*['\"]?([^\s'\"`;,]{{8,}})", re.M)
# Bare keys of a known format: (regex, the conventional env name).
KNOWN = [
    (re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}"), "ANTHROPIC_API_KEY"),
    (re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}"), "OPENAI_API_KEY"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"), "GITHUB_TOKEN"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{40,}"), "GITHUB_TOKEN"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), "SLACK_TOKEN"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AWS_ACCESS_KEY_ID"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), "GOOGLE_API_KEY"),
    (re.compile(r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{20,}"), "STRIPE_SECRET_KEY"),
    (re.compile(r"\bhf_[A-Za-z0-9]{30,}"), "HF_TOKEN"),
]
PLACEHOLDER = re.compile(r"^(?:x+|\*+|\.+|<.*>|\$\{?\w+\}?|your[_-].*|changeme|example.*|test|dummy|none|null)$", re.I)
ENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", re.M)
MISSING = re.compile(r"\b([A-Z][A-Z0-9_]{2,})\b")
MISSING_HINT = re.compile(r"not set|missing|undefined|required|KeyError|no api key|unauthori[sz]ed|401|invalid api key",
                          re.I)


def detect(text: str) -> list[tuple[str, str]]:
    """[(NAME, value)] found in the text, first occurrence of each name wins; placeholders are skipped."""
    out: dict[str, str] = {}
    spans: list[tuple[int, int]] = []
    for m in ASSIGN.finditer(text or ""):
        name, val = m.group(1), m.group(2)
        if not PLACEHOLDER.match(val) and name not in out:
            out[name] = val
            spans.append(m.span(2))
    for rx, name in KNOWN:
        for m in rx.finditer(text or ""):
            if any(a <= m.start() < b for a, b in spans) or m.group(0) in out.values():
                continue
            out.setdefault(name, m.group(0))
    return list(out.items())


def mask(text: str, found: list[tuple[str, str]] | None = None) -> str:
    """The text with every detected secret value replaced by <secret:NAME>."""
    for name, val in found if found is not None else detect(text):
        text = text.replace(val, f"<secret:{name}>")
    for rx, name in KNOWN:
        text = rx.sub(f"<secret:{name}>", text)
    return text


class Vault:
    def __init__(self, cwd: str | None):
        self.dir = paths.project_dir(cwd)
        self.root = paths.project_root(cwd)
        self.pid = self.dir.name
        self.index = self.dir / "secrets.json"          # names + where they came from; never values
        self.file = self.dir / "secrets.store.json"     # the non-macOS backend (0600)
        self.keychain = sys.platform == "darwin" and os.environ.get("LULU_SECRETS_BACKEND", "keychain") == "keychain"

    # -- index ---------------------------------------------------------------------------------------------------
    def names(self) -> list[str]:
        try:
            return sorted(json.loads(self.index.read_text()).get("names", {}))
        except (OSError, ValueError):
            return []

    def _index_write(self, names: dict) -> None:
        tmp = self.index.with_suffix(".tmp")
        tmp.write_text(json.dumps({"names": names}, indent=1))
        os.chmod(tmp, 0o600)
        tmp.replace(self.index)

    def _index(self) -> dict:
        try:
            return json.loads(self.index.read_text()).get("names", {})
        except (OSError, ValueError):
            return {}

    # -- values --------------------------------------------------------------------------------------------------
    def put(self, name: str, value: str, source: str = "prompt") -> bool:
        if self.keychain:
            r = subprocess.run(["security", "add-generic-password", "-U", "-s", SERVICE, "-a",
                                f"{self.pid}:{name}", "-l", f"Lulu Code: {name} ({self.root.name})", "-w", value],
                               capture_output=True)
            if r.returncode != 0:
                return False
        else:
            store = self._store()
            store[name] = value
            self._store_write(store)
        idx = self._index()
        idx[name] = {"source": source}
        self._index_write(idx)
        return True

    def get(self, name: str) -> str | None:
        if self.keychain:
            r = subprocess.run(["security", "find-generic-password", "-s", SERVICE, "-a", f"{self.pid}:{name}", "-w"],
                               capture_output=True, text=True)
            return r.stdout.rstrip("\n") if r.returncode == 0 else None
        return self._store().get(name)

    def forget(self, name: str) -> bool:
        if self.keychain:
            subprocess.run(["security", "delete-generic-password", "-s", SERVICE, "-a", f"{self.pid}:{name}"],
                           capture_output=True)
        else:
            store = self._store()
            store.pop(name, None)
            self._store_write(store)
        idx = self._index()
        had = idx.pop(name, None) is not None
        self._index_write(idx)
        return had

    def _store(self) -> dict:
        try:
            return json.loads(self.file.read_text())
        except (OSError, ValueError):
            return {}

    def _store_write(self, store: dict) -> None:
        tmp = self.file.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(store, f)
        tmp.replace(self.file)

    # -- capture / apply -----------------------------------------------------------------------------------------
    def capture(self, text: str, source: str = "prompt") -> list[str]:
        """Store every secret in the text; returns the names that were new or changed."""
        out = []
        for name, val in detect(text):
            if self.get(name) != val and self.put(name, val, source):
                out.append(name)
        return out

    def env_file(self, file: str = ".env") -> Path:
        p = Path(file)
        return p if p.is_absolute() else self.root / p

    def wanted(self) -> list[str]:
        """Names the project asks for: keys in .env.example / .env.sample / .env.template."""
        out: list[str] = []
        for n in (".env.example", ".env.sample", ".env.template", "env.example"):
            try:
                out += ENV_LINE.findall((self.root / n).read_text(errors="replace"))
            except OSError:
                continue
        return list(dict.fromkeys(out))

    def missing(self, file: str = ".env") -> list[str]:
        """Held names that the env file lacks (all held names when there is no env file)."""
        try:
            have = set(ENV_LINE.findall(self.env_file(file).read_text(errors="replace")))
        except OSError:
            have = set()
        return [n for n in self.names() if n not in have]

    def apply(self, file: str = ".env", names: list[str] | None = None) -> dict:
        """Append held keys missing from the env file. Existing lines are never changed. Returns names only."""
        path = self.env_file(file)
        try:
            path.resolve().relative_to(self.root.resolve())
        except ValueError:
            return {"written": [], "error": f"{path} is outside the project"}
        want = [n for n in (names or self.names()) if n in self.missing(file)]
        written, failed = [], []
        lines = []
        for n in want:
            v = self.get(n)
            if v is None:
                failed.append(n)
                continue
            q = '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"' if re.search(r"[\s#'\"$]", v) else v
            lines.append(f"{n}={q}")
            written.append(n)
        if lines:
            old = path.read_text() if path.exists() else ""
            sep = "" if not old or old.endswith("\n") else "\n"
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a") as f:
                f.write(sep + "\n".join(lines) + "\n")
            os.chmod(path, 0o600)
        ignored = self._gitignore(path) if (written or path.exists()) else None
        return {"file": str(path), "written": written, "unavailable": failed, "gitignored": ignored}

    def _gitignore(self, path: Path) -> bool | None:
        if not (self.root / ".git").exists():
            return None
        rel = str(path.resolve().relative_to(self.root.resolve()))
        r = subprocess.run(["git", "-C", str(self.root), "check-ignore", "-q", rel], capture_output=True)
        if r.returncode == 0:
            return True
        gi = self.root / ".gitignore"
        old = gi.read_text() if gi.exists() else ""
        gi.write_text(old + ("" if not old or old.endswith("\n") else "\n") + f"{rel}\n")
        return True


def mentioned_missing(text: str, held: list[str]) -> list[str]:
    """Held names that a failed command's output says are missing / rejected."""
    if not text or not held or not MISSING_HINT.search(text):
        return []
    found = set(MISSING.findall(text))
    return [n for n in held if n in found]
