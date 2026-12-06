"""Code RAG for the agent: pointers (file:line + the definitions there), never file contents.

The agent can read files itself; what it lacks is knowing WHERE to look in a repository it has not opened yet. So the
index answers "which ~40-line regions of this repo are about what the developer just said", and the hook injects a few
`path:start-end (defs)` pointers.

Index (~/.lulu/projects/<hash>/rag/): chunks.db (SQLite: files with mtime/size, chunks with path/lines/defs, an FTS5
table over path + defs + identifiers) and vecs.npy / ids.npy (float16 MiniLM vectors from the model server's
POST /v1/embed, kind=doc). Incremental: only files whose mtime or size changed are re-chunked and re-embedded. Built in a
detached background process (`lulu-arc index`), never in a hook.

Query: hybrid. FTS5 bm25 over identifiers (exact symbol names win) + cosine over the vectors (meaning), fused by rank.
Without numpy or without the embedder it is FTS only.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import time
from pathlib import Path

from . import wms
from .paths import project_dir, project_root

CHUNK = 40
OVERLAP = 8
MAX_FILE = 300_000
MAX_FILES = 6000
MAX_CHUNKS = 30000
SKIP_DIRS = re.compile(r"(^|/)(node_modules|\.git|dist|build|out|target|\.next|\.venv|venv|env|__pycache__|vendor|"
                       r"third_party|\.mypy_cache|\.pytest_cache|coverage|\.idea|\.vscode|Pods|DerivedData|\.gradle)(/|$)")
SKIP_EXT = re.compile(r"\.(png|jpe?g|gif|webp|ico|icns|pdf|zip|gz|tgz|bz2|xz|7z|tar|mp[34]|wav|flac|ogg|m4a|mov|avi|"
                      r"woff2?|ttf|otf|eot|so|dylib|dll|a|o|bin|exe|class|jar|pyc|onnx|safetensors|pt|npz|npy|"
                      r"parquet|db|sqlite|lock|min\.js|map|svg)$", re.I)
RE_DEF = re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:pub(?:\(\w+\))?\s+)?(?:static\s+)?"
                    r"(?:def|class|function|func|fn|interface|type|struct|enum|trait|impl|module|object|"
                    r"const|let|var|val)\s+([A-Za-z_$][\w$]*)", re.M)
RE_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")


def rag_dir(cwd: str | None) -> Path:
    d = project_dir(cwd) / "rag"
    d.mkdir(exist_ok=True)
    return d


def _db(d: Path) -> sqlite3.Connection:
    db = sqlite3.connect(str(d / "chunks.db"), timeout=5)
    db.executescript("""
    create table if not exists files(path text primary key, mtime real, size integer);
    create table if not exists chunks(id integer primary key autoincrement, path text, start integer, end integer,
        defs text, embedded integer default 0);
    create index if not exists chunks_path on chunks(path);
    create virtual table if not exists fts using fts5(path, defs, body, content='', tokenize='unicode61');
    create table if not exists meta(k text primary key, v text);
    """)
    return db


def list_files(root: Path) -> list[str]:
    try:
        r = subprocess.run(["git", "-C", str(root), "ls-files", "-co", "--exclude-standard"], capture_output=True,
                           text=True, timeout=20)
        files = r.stdout.splitlines() if r.returncode == 0 else []
    except (OSError, subprocess.SubprocessError):
        files = []
    if not files:
        files = [str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()][:MAX_FILES * 2]
    return [f for f in files if not SKIP_DIRS.search(f) and not SKIP_EXT.search(f)][:MAX_FILES]


def chunk_text(text: str) -> list[tuple[int, int, str, str]]:
    """(start, end, defs, identifier body) per ~CHUNK-line window, 1-based inclusive lines."""
    lines = text.splitlines()
    out = []
    i = 0
    while i < len(lines):
        j = min(len(lines), i + CHUNK)
        seg = "\n".join(lines[i:j])
        defs = list(dict.fromkeys(RE_DEF.findall(seg)))[:12]
        idents = " ".join(list(dict.fromkeys(RE_IDENT.findall(seg)))[:200])
        out.append((i + 1, j, " ".join(defs), idents))
        if j == len(lines):
            break
        i = j - OVERLAP
    return out


def _doc_text(path: str, defs: str, body: str) -> str:
    """What the embedder sees (it reads ~64 tokens): the path, the definitions, then identifiers."""
    return f"{path.replace('/', ' / ')} :: {defs} :: {body[:300]}"


def build(cwd: str | None, embed: bool = True, log=lambda *a: None) -> dict:
    root = project_root(cwd)
    d = rag_dir(cwd)
    db = _db(d)
    with db:
        db.execute("insert or replace into meta values('root', ?)", (str(root),))
    have = {p: (m, s) for p, m, s in db.execute("select path, mtime, size from files")}
    files = list_files(root)
    seen, changed, removed = set(files), [], [p for p in have if p not in set(files)]
    for f in files:
        p = root / f
        try:
            st = p.stat()
        except OSError:
            removed.append(f)
            continue
        if st.st_size > MAX_FILE:
            continue
        if have.get(f) != (st.st_mtime, st.st_size):
            changed.append((f, st.st_mtime, st.st_size))
    with db:
        for f in removed + [c[0] for c in changed]:
            for (cid,) in db.execute("select id from chunks where path=?", (f,)).fetchall():
                db.execute("insert into fts(fts, rowid, path, defs, body) values('delete', ?, '', '', '')", (cid,))
            db.execute("delete from chunks where path=?", (f,))
            db.execute("delete from files where path=?", (f,))
        n_chunks = db.execute("select count(*) from chunks").fetchone()[0]
        for f, mt, sz in changed:
            try:
                raw = (root / f).read_bytes()
            except OSError:
                continue
            if b"\0" in raw[:4096]:
                continue
            text = raw.decode("utf-8", "replace")
            for s, e, defs, body in chunk_text(text):
                if n_chunks >= MAX_CHUNKS:
                    break
                cur = db.execute("insert into chunks(path, start, end, defs) values(?,?,?,?)", (f, s, e, defs))
                db.execute("insert into fts(rowid, path, defs, body) values(?,?,?,?)",
                           (cur.lastrowid, f.replace("/", " "), defs, body))
                n_chunks += 1
            db.execute("insert or replace into files values(?,?,?)", (f, mt, sz))
    stats = {"files": len(seen), "changed": len(changed), "removed": len(removed),
             "chunks": db.execute("select count(*) from chunks").fetchone()[0], "embedded": 0}
    if embed:
        stats["embedded"] = _embed_pending(db, d, log)
    with db:
        db.execute("insert or replace into meta values('built', ?)", (str(time.time()),))
    db.close()
    return stats


def _embed_pending(db: sqlite3.Connection, d: Path, log) -> int:
    try:
        import numpy as np
    except ImportError:
        return 0
    ids_f, vec_f = d / "ids.npy", d / "vecs.npy"
    live = {r[0] for r in db.execute("select id from chunks")}
    if ids_f.exists() and vec_f.exists():
        ids, vecs = np.load(ids_f), np.load(vec_f)
        keep = np.array([i in live for i in ids], bool) if len(ids) else np.zeros(0, bool)
        ids, vecs = ids[keep], vecs[keep]
    else:
        ids, vecs = np.zeros(0, np.int64), np.zeros((0, 384), np.float16)
    have = set(ids.tolist())
    todo = [(cid, p, defs) for cid, p, defs in db.execute("select id, path, defs from chunks order by id")
            if cid not in have]
    body = {}
    if todo:
        # The FTS table is contentless; rebuild the doc text from defs + path (+ identifiers re-read from disk).
        root = Path(db.execute("select v from meta where k='root'").fetchone()[0]) if db.execute(
            "select v from meta where k='root'").fetchone() else None
        cache: dict = {}
        for cid, p, _ in todo:
            if root is None:
                break
            if p not in cache:
                try:
                    cache[p] = (root / p).read_text("utf-8", "replace").splitlines()
                except OSError:
                    cache[p] = []
            s, e = db.execute("select start, end from chunks where id=?", (cid,)).fetchone()
            body[cid] = " ".join(list(dict.fromkeys(RE_IDENT.findall("\n".join(cache[p][s - 1:e]))))[:60])
    new_ids, new_vecs = [], []
    B = 64
    for k in range(0, len(todo), B):
        part = todo[k:k + B]
        vs = wms.embed([_doc_text(p, defs, body.get(cid, "")) for cid, p, defs in part], kind="doc", timeout=30)
        if not vs:
            log("embedder unavailable; FTS only")
            break
        new_ids += [cid for cid, _, _ in part]
        new_vecs += vs
    if new_ids:
        dim = len(new_vecs[0])
        if vecs.shape[1] != dim:
            vecs = np.zeros((0, dim), np.float16)
            ids = np.zeros(0, np.int64)
        ids = np.concatenate([ids, np.array(new_ids, np.int64)])
        vecs = np.concatenate([vecs, np.array(new_vecs, np.float16)])
    np.save(ids_f, ids)
    np.save(vec_f, vecs)
    return len(new_ids)


def status(cwd: str | None) -> dict:
    d = rag_dir(cwd)
    if not (d / "chunks.db").exists():
        return {"built": None, "chunks": 0}
    db = _db(d)
    b = db.execute("select v from meta where k='built'").fetchone()
    n = db.execute("select count(*) from chunks").fetchone()[0]
    db.close()
    return {"built": float(b[0]) if b else None, "chunks": n, "vectors": (d / "vecs.npy").exists()}


def stale(cwd: str | None, max_age_s: float = 600) -> bool:
    b = status(cwd).get("built")
    return b is None or time.time() - b > max_age_s


def spawn_build(cwd: str | None) -> bool:
    """Start `lulu-arc index` detached (one at a time per project: a lock file with the pid)."""
    d = rag_dir(cwd)
    lock = d / "build.lock"
    try:
        if lock.exists() and time.time() - lock.stat().st_mtime < 900:
            pid = int(lock.read_text().strip() or 0)
            if pid:
                os.kill(pid, 0)
                return False
    except (OSError, ValueError):
        pass
    import sys
    logd = Path(wms.HOME) / "logs"
    logd.mkdir(parents=True, exist_ok=True)
    with open(logd / "index.log", "ab") as lf:
        p = subprocess.Popen([sys.executable, "-m", "lulu_arc.cli", "index", "--cwd", str(project_root(cwd))],
                             stdout=lf, stderr=lf, stdin=subprocess.DEVNULL, start_new_session=True,
                             cwd=str(Path(__file__).resolve().parents[1]))
    lock.write_text(str(p.pid))
    return True


def _fts_query(text: str, symbols: list[str]) -> str:
    words = list(dict.fromkeys(symbols + [w for w in RE_IDENT.findall(text) if len(w) > 3]))[:24]
    return " OR ".join('"' + w.replace('"', "") + '"' for w in words)


def query(cwd: str | None, text: str, symbols: list[str] | None = None, k: int = 5, use_vectors: bool = True) -> list:
    """Top-k pointers: [{"path","start","end","defs","score"}], at most 2 per file."""
    d = rag_dir(cwd)
    if not (d / "chunks.db").exists():
        return []
    db = _db(d)
    ranks: dict[int, float] = {}
    q = _fts_query(text, symbols or [])
    if q:
        try:
            rows = db.execute("select rowid, bm25(fts, 2.0, 4.0, 1.0) from fts where fts match ? order by 2 limit 30",
                              (q,)).fetchall()
            for r, (cid, _) in enumerate(rows):
                ranks[cid] = ranks.get(cid, 0.0) + 1.0 / (10 + r)
        except sqlite3.OperationalError:
            pass
    cos_best: dict[int, float] = {}
    if use_vectors and (d / "vecs.npy").exists():
        try:
            import numpy as np
            vq = wms.embed([text[:500]], kind="query", timeout=1.0)
            if vq:
                ids, vecs = np.load(d / "ids.npy"), np.load(d / "vecs.npy", mmap_mode="r")
                if len(ids):
                    sims = np.asarray(vecs, np.float32) @ np.asarray(vq[0], np.float32)
                    top = np.argsort(-sims)[:30]
                    for r, i in enumerate(top):
                        cid = int(ids[i])
                        ranks[cid] = ranks.get(cid, 0.0) + 1.0 / (10 + r)
                        cos_best[cid] = float(sims[i])
        except Exception:  # noqa: BLE001 - fail open
            pass
    out, per_file = [], {}
    for cid, sc in sorted(ranks.items(), key=lambda x: -x[1]):
        row = db.execute("select path, start, end, defs from chunks where id=?", (cid,)).fetchone()
        if not row or per_file.get(row[0], 0) >= 2:
            continue
        per_file[row[0]] = per_file.get(row[0], 0) + 1
        out.append({"path": row[0], "start": row[1], "end": row[2], "defs": row[3], "score": round(sc, 4),
                    "cos": round(cos_best.get(cid, 0.0), 3)})
        if len(out) >= k:
            break
    db.close()
    return out


if __name__ == "__main__":
    import sys
    print(json.dumps(build(sys.argv[1] if len(sys.argv) > 1 else None), indent=1))
