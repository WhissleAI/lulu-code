"""lulu-arc: run and inspect Lulu·Arc.

    lulu-arc serve [--port 8100] [--quiet]   start whissle-model-server (local profile, per-install token), detached
    lulu-arc link-models                     lay out ~/.lulu/models from an installed Outpost Luna (no download)
    lulu-arc status                          server health, director stats, index state
    lulu-arc index [--cwd DIR]               build / refresh the code index for a repository (incremental)
    lulu-arc hook <prompt|post-tool|stop|session-start|session-end> [--client opencode]
                                             one hook: JSON on stdin, JSON on stdout ({"context"} / {"block"})
    lulu-arc names [--cwd DIR]               the project's vocabulary for the Arc ear's biasing list (JSON)
    lulu-arc stats                           the director's numbers for this user
    lulu-arc train                           ask the server to fit this user's director now
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "lulu_arc"

from lulu_arc import paths, wms  # noqa: E402

LUNA_APP = Path("/Applications/Outpost Luna.app/Contents/Resources/native")
LUNA_ASSETS = Path.home() / "Library/Application Support/Outpost Luna/assets"


WMS_GIT = "WhissleAI/whissle-model-server"
WMS_SRC = wms.WHISSLE_HOME / "src" / "whissle-model-server"


def find_wms() -> Path | None:
    """A whissle-model-server checkout (the folder holding whissle_model_server/ and install.py): LULU_WMS_REPO, the
    shared install's repo, its own copy (~/.whissle/src), or an installed package. Developers point LULU_WMS_REPO
    at their checkout's wms/ folder."""
    cands = [os.environ.get("LULU_WMS_REPO"), _installed_repo(), str(WMS_SRC / "wms")]
    for c in cands:
        if c and (Path(c) / "whissle_model_server" / "__main__.py").exists():
            return Path(c)
    try:
        import importlib.util
        spec = importlib.util.find_spec("whissle_model_server")
        if spec and spec.origin:
            return Path(spec.origin).parents[1]
    except Exception:  # noqa: BLE001
        pass
    return None


def _installed_repo() -> str | None:
    try:
        return json.loads((wms.WHISSLE_HOME / "server.json").read_text()).get("repo")
    except Exception:  # noqa: BLE001
        return None


RELEASE = Path(__file__).with_name("server_release.json")


def _pinned() -> dict:
    return json.loads(RELEASE.read_text())


def _package_commit() -> str | None:
    try:
        return json.loads((WMS_SRC / "RELEASE.json").read_text()).get("commit")
    except Exception:  # noqa: BLE001
        return None


def fetch_package(rel: dict | None = None) -> Path:
    """Download the server package pinned in server_release.json (a public link: no GitHub access needed), check its
    sha256 before unpacking, and put it at ~/.whissle/src/whissle-model-server (replacing an older package)."""
    import hashlib
    import shutil
    import tarfile
    import tempfile
    import urllib.request
    rel = rel or _pinned()
    WMS_SRC.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=WMS_SRC.parent) as tmp:
        tgz = Path(tmp) / "server.tar.gz"
        print(f"downloading whissle-model-server {rel['version']} ({rel['commit']}, {rel['size'] / 1e6:.1f} MB)")
        req = urllib.request.Request(rel["url"], headers={"User-Agent": "lulu-code"})
        h = hashlib.sha256()
        with urllib.request.urlopen(req, timeout=120) as r, open(tgz, "wb") as f:   # noqa: S310 (pinned url)
            while chunk := r.read(1 << 20):
                h.update(chunk)
                f.write(chunk)
        if h.hexdigest() != rel["sha256"]:
            raise IOError(f"server package sha256 {h.hexdigest()[:12]}..., expected {rel['sha256'][:12]}...")
        out = Path(tmp) / "x"
        with tarfile.open(tgz) as tar:
            for m in tar.getmembers():
                if m.issym() or m.islnk() or m.name.startswith("/") or ".." in Path(m.name).parts:
                    raise IOError(f"server package: unsafe entry {m.name}")
            tar.extractall(out)   # noqa: S202 (members checked above)
        new = out / "whissle-model-server"
        if not (new / "wms" / "install.py").exists():
            raise IOError("server package: no whissle-model-server/wms/install.py inside")
        if WMS_SRC.exists():
            shutil.rmtree(WMS_SRC)
        shutil.move(str(new), str(WMS_SRC))
    return WMS_SRC / "wms"


def _git_fetch(ref: str) -> int:
    import shutil
    br = ["--branch", ref] if ref else []
    if shutil.which("gh"):
        cmd = ["gh", "repo", "clone", WMS_GIT, str(WMS_SRC), "--", "--depth", "1", *br]
    else:
        cmd = ["git", "clone", "--depth", "1", *br, f"https://github.com/{WMS_GIT}.git", str(WMS_SRC)]
    if WMS_SRC.exists():
        shutil.rmtree(WMS_SRC)
    return subprocess.run(cmd).returncode


def cmd_install(a) -> int:
    """Install the shared Whissle model server natively (no Docker): get its code if needed, then its own
    install.py builds the native engines, downloads the chosen weights, writes ~/.whissle/server.json, starts it.

    The code comes from the package pinned in server_release.json (public, sha256-checked), so no access to the
    private repo is needed. A git checkout at ~/.whissle/src is pulled instead, and --ref (or LULU_WMS_REF) clones a
    branch for Whissle developers; LULU_WMS_REPO points at a checkout of your own."""
    repo = find_wms()
    ref = a.ref or os.environ.get("LULU_WMS_REF") or ""
    ours = repo is None or WMS_SRC in repo.parents
    if ours and ref:
        print(f"fetching whissle-model-server ({ref}) from GitHub into {WMS_SRC}")
        if _git_fetch(ref) != 0:
            print(f"could not fetch {WMS_GIT}: it needs WhissleAI access (`gh auth login`)", file=sys.stderr)
            return 2
        repo = WMS_SRC / "wms"
    elif ours and (WMS_SRC / ".git").exists():
        subprocess.run(["git", "-C", str(WMS_SRC), "pull", "-q", "--ff-only"])
        repo = WMS_SRC / "wms"
    elif ours and (repo is None or _package_commit() != _pinned()["commit"]):
        try:
            repo = fetch_package()
        except Exception as e:  # noqa: BLE001
            print(f"could not get the model server package: {e}", file=sys.stderr)
            return 2
    cmd = [sys.executable if sys.version_info >= (3, 11) else "python3", str(repo / "install.py"),
           "--assets", a.assets, "-y"]
    if a.autostart:
        cmd.append("--autostart")
    recipe = _find_recipe()
    env = {**os.environ}
    if recipe:
        env.setdefault("WMS_DIRECTOR_RECIPE", str(recipe))
    return subprocess.run(cmd, env=env).returncode


def link_models(quiet: bool = False) -> Path:
    """~/.lulu/models in the server's standard layout, linked to an installed Outpost Luna's assets when present.
    The native libraries are NOT linked here: they are passed by their real path inside the signed .app (ARC_LIB /
    ARCTAG_LIB), because the server accepts a re-signed ONNX Runtime only when it sits inside an app bundle."""
    m = paths.home() / "models"
    m.mkdir(parents=True, exist_ok=True)
    links = {"arc-space": LUNA_ASSETS / "ear", "arctag": LUNA_ASSETS / "tagger", "minilm": LUNA_ASSETS / "embedder",
             "native": LUNA_APP}
    for name, src in links.items():
        dst = m / name
        if src.exists() and not dst.exists():
            dst.symlink_to(src)
            if not quiet:
                print(f"linked {dst} -> {src}")
    return m


def server_env(port: int, token: str) -> dict:
    env = dict(os.environ)
    m = link_models(quiet=True)
    # The shared base server: every registered app (WMS_APPS unset), the server's own data dir (~/.whissle/wms) so
    # every local app's director learns in one place. Override either through the environment.
    env.update({"WMS_PROFILE": "local", "WMS_MODELS_DIR": str(m), "WMS_TOKEN": token, "OS_TTS": "off",
                "STEER_TTS": env.get("STEER_TTS", "off")})
    if (LUNA_APP / "libarc.dylib").exists():
        env.setdefault("ARC_LIB", str(LUNA_APP / "libarc.dylib"))
        env.setdefault("ARCTAG_LIB", str(LUNA_APP / "libarctag.dylib"))
    recipe = _find_recipe()
    if recipe and "WMS_DIRECTOR_RECIPE" not in env:
        env["WMS_DIRECTOR_RECIPE"] = str(recipe)
    py = _torch_python()
    if py and "WMS_TRAIN_PYTHON" not in env:
        env["WMS_TRAIN_PYTHON"] = py
    return env


def _find_recipe() -> Path | None:
    """PromptingNemo-private recipes/app_director (full per-user retrains): LULU_DIRECTOR_RECIPE or a sibling checkout."""
    base = Path.home() / "Desktop/work/whissle"
    for c in (os.environ.get("LULU_DIRECTOR_RECIPE"), base / "PromptingNemo-private/recipes/app_director",
              base / "wt-pn-app-director/recipes/app_director"):
        if c and (Path(c) / "auto.py").exists():
            return Path(c)
    return None


def _torch_python() -> str | None:
    """A Python that can import torch, for the server's full retrains (its own venv has no torch)."""
    import shutil
    import subprocess
    for c in (os.environ.get("LULU_TRAIN_PYTHON"), shutil.which("python3"), shutil.which("python")):
        if not c:
            continue
        try:
            if subprocess.run([c, "-c", "import torch"], capture_output=True, timeout=30).returncode == 0:
                return c
        except (OSError, subprocess.SubprocessError):
            continue
    return None


def cmd_serve(a) -> int:
    if wms.health(timeout=0.5):
        if not a.quiet:
            print(f"model server already up at {wms.base_url()}")
        return 0
    installed = {}
    try:
        installed = json.loads((wms.WHISSLE_HOME / "server.json").read_text())
    except Exception:  # noqa: BLE001
        pass
    if installed.get("launcher") and Path(installed["launcher"]).exists():
        # The shared install (install.py): start its launcher, the same server every local app uses.
        logd = wms.WHISSLE_HOME / "logs"
        logd.mkdir(parents=True, exist_ok=True)
        with open(logd / "server.out", "ab") as lf:
            p = subprocess.Popen([installed["launcher"]], stdout=lf, stderr=lf, stdin=subprocess.DEVNULL,
                                 start_new_session=True)
        if a.quiet:
            return 0
        for _ in range(90):
            if wms.health(timeout=0.5):
                print(f"model server up at {installed['url']} (pid {p.pid})")
                return 0
            time.sleep(0.5)
        print(f"started (pid {p.pid}); not healthy yet, see {logd}")
        return 1
    repo = find_wms()
    if not repo:
        print("whissle-model-server not found: set LULU_WMS_REPO to its checkout", file=sys.stderr)
        return 2
    py = repo / ".venv" / "bin" / "python"
    py = py if py.exists() else Path(sys.executable)
    token = secrets.token_urlsafe(24)
    logd = paths.home() / "logs"
    logd.mkdir(parents=True, exist_ok=True)
    with open(logd / "wms.log", "ab") as lf:
        p = subprocess.Popen([str(py), "-m", "whissle_model_server", "--port", str(a.port)], cwd=str(repo),
                             env=server_env(a.port, token), stdout=lf, stderr=lf, stdin=subprocess.DEVNULL,
                             start_new_session=True)
    conf = {"url": f"http://127.0.0.1:{a.port}", "token": token, "pid": p.pid, "started": time.time(),
            "repo": str(repo)}
    f = paths.home() / "wms.json"
    f.write_text(json.dumps(conf))
    os.chmod(f, 0o600)
    if a.quiet:
        return 0
    for _ in range(60):
        if wms.health(timeout=0.5):
            print(f"model server up at {conf['url']} (pid {p.pid})")
            return 0
        time.sleep(0.5)
    print(f"started (pid {p.pid}); not healthy yet, see {logd / 'wms.log'}")
    return 1


def cmd_status(a) -> int:
    h = wms.health(timeout=1.0)
    out = {"server": wms.base_url(), "up": bool(h)}
    if h:
        out["models"] = {k: bool(v.get("loaded", v.get("available"))) for k, v in h.get("models", {}).items()
                         if isinstance(v, dict)}
    from lulu_arc import rag
    out["index"] = rag.status(a.cwd)
    out["director"] = wms.director_stats(paths.local_user())
    print(json.dumps(out, indent=1))
    return 0


def cmd_index(a) -> int:
    from lulu_arc import rag
    t = time.time()
    st = rag.build(a.cwd, embed=not a.no_embed, log=lambda *x: print(*x, file=sys.stderr))
    st["s"] = round(time.time() - t, 1)
    print(json.dumps(st))
    try:
        (rag.rag_dir(a.cwd) / "build.lock").unlink()
    except OSError:
        pass
    return 0


HOOKS = {"prompt": "on_prompt", "post-tool": "on_post_tool", "stop": "on_stop", "session-start": "on_session_start",
         "session-end": "on_session_end"}


def cmd_hook(a) -> int:
    from lulu_arc import engine
    try:
        data = json.load(sys.stdin)
    except Exception:  # noqa: BLE001
        data = {}
    try:
        fn = getattr(engine, HOOKS[a.name])
        out = fn(data, client=a.client) if a.name == "prompt" else fn(data)
    except Exception as e:  # noqa: BLE001 - fail open
        print(f"lulu-arc hook {a.name}: {e}", file=sys.stderr)
        out = {}
    print(json.dumps(out, default=str))
    return 0


def _spoken(sym: str) -> str:
    """fetchUser -> "fetch user", parse_config -> "parse config": how a name is said aloud."""
    import re
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", sym).replace("_", " ").replace("-", " ").lower().strip()


def cmd_secrets(a) -> int:
    from lulu_arc.secrets import Vault
    v = Vault(a.cwd)
    if a.action == "add":
        import getpass
        val = sys.stdin.readline().strip() if not sys.stdin.isatty() else getpass.getpass(f"{a.names[0]}: ")
        print("stored" if val and v.put(a.names[0], val, "cli") else "not stored")
    elif a.action == "apply":
        print(json.dumps(v.apply(a.file, a.names or None)))
    elif a.action == "forget":
        print(json.dumps({"forgot": [n for n in a.names if v.forget(n)]}))
    else:
        print(json.dumps({"held": v.names(), "missing": v.missing(a.file), "wanted": v.wanted()}, indent=1))
    return 0


def cmd_import(a) -> int:
    from lulu_arc import importer
    r = importer.run(dry_run=a.dry_run, include_active=a.include_active, capture_secrets=a.capture_secrets,
                     project=a.project, limit=a.limit, fit=not a.no_fit)
    fit = r.pop("fit", None)
    print(json.dumps(r, default=str))
    if fit is not None:
        print(json.dumps(fit, indent=1, default=str))
    return 0 if "error" not in r else 1


def cmd_names(a) -> int:
    """The project's vocabulary for the Arc ear's biasing list (claude-voice --local-ear): top ledger symbols,
    file stems and people, with their spoken forms as aliases."""
    from lulu_arc.ledger import Ledger
    out = []
    try:
        led = Ledger(a.cwd)
        for kind, value, _ in led.top(a.k, ("symbol", "file", "person", "term")):
            name = value.rsplit("/", 1)[-1].split(".")[0] if kind == "file" else value
            if any(o["name"] == name for o in out):
                continue
            sp = _spoken(name)
            out.append({"name": name, "kind": "person" if kind == "person" else "term",
                        "aliases": [sp] if sp and sp != name.lower() else []})
        led.close()
    except Exception:  # noqa: BLE001
        pass
    print(json.dumps(out))
    return 0


def cmd_stats(a) -> int:
    print(json.dumps(wms.director_stats(paths.local_user()), indent=1))
    return 0


def cmd_train(a) -> int:
    r = wms._req("POST", f"/v1/director/{wms.APP}/train", {"user": paths.local_user()}, timeout=60)
    print(json.dumps(r, indent=1) if r is not None else "the server has no director training route (or is down)")
    return 0 if r is not None else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="lulu-arc", description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=int(os.environ.get("LULU_WMS_PORT", 8100)))
    s.add_argument("--quiet", action="store_true")
    s.set_defaults(fn=cmd_serve)
    s = sub.add_parser("install", help="install the shared Whissle model server natively (no Docker)")
    s.add_argument("--assets", default="minimal", help="minimal | voice | full | comma list (tagger,embedder,ear,...)")
    s.add_argument("--autostart", action="store_true",
                   help="always on (start at login); default: on demand, runs while a coding session is open")
    s.add_argument("--ref", default="", help="Whissle developers: clone this whissle-model-server branch/tag from "
                   "GitHub instead of the pinned package (env LULU_WMS_REF)")
    s.set_defaults(fn=cmd_install)
    s = sub.add_parser("secrets", help="project keys held in the keychain: list | add NAME | apply | forget NAME")
    s.add_argument("action", choices=["list", "add", "apply", "forget"])
    s.add_argument("names", nargs="*")
    s.add_argument("--file", default=".env")
    s.add_argument("--cwd", default=os.getcwd())
    s.set_defaults(fn=cmd_secrets)
    s = sub.add_parser("import", help="learn from the Claude Code sessions already on this machine")
    s.add_argument("--dry-run", action="store_true", help="count only, change nothing")
    s.add_argument("--include-active", action="store_true", help="also sessions written to in the last 10 minutes")
    s.add_argument("--capture-secrets", action="store_true", help="put keys found in old prompts in the keychain")
    s.add_argument("--project", default="", help="only ~/.claude/projects folders containing this text")
    s.add_argument("--limit", type=int, default=0, help="only the N most recent sessions")
    s.add_argument("--no-fit", action="store_true", help="do not fit the personal adapter afterwards")
    s.set_defaults(fn=cmd_import)
    sub.add_parser("link-models").set_defaults(fn=lambda a: (print(link_models()), 0)[1])
    s = sub.add_parser("status")
    s.add_argument("--cwd", default=os.getcwd())
    s.set_defaults(fn=cmd_status)
    s = sub.add_parser("index")
    s.add_argument("--cwd", default=os.getcwd())
    s.add_argument("--no-embed", action="store_true")
    s.set_defaults(fn=cmd_index)
    s = sub.add_parser("hook")
    s.add_argument("name", choices=sorted(HOOKS))
    s.add_argument("--client", default="claude-code")
    s.set_defaults(fn=cmd_hook)
    s = sub.add_parser("names")
    s.add_argument("--cwd", default=os.getcwd())
    s.add_argument("-k", type=int, default=60)
    s.set_defaults(fn=cmd_names)
    sub.add_parser("stats").set_defaults(fn=cmd_stats)
    sub.add_parser("train").set_defaults(fn=cmd_train)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
