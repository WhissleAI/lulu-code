import subprocess

from lulu_arc import rag


def test_fts_index_and_query(tmp_path):
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "auth.py").write_text("def fetch_user(uid):\n    return retry_policy(uid)\n\n" * 3)
    (repo / "src" / "billing.py").write_text("class Invoice:\n    def total(self):\n        return 0\n")
    (repo / "node_modules").mkdir()
    (repo / "node_modules" / "junk.js").write_text("function fetch_user(){}")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    st = rag.build(str(repo), embed=False)
    assert st["files"] == 2 and st["chunks"] >= 2
    hits = rag.query(str(repo), "where is fetch_user defined", ["fetch_user"], use_vectors=False)
    assert hits and hits[0]["path"] == "src/auth.py" and "fetch_user" in hits[0]["defs"]
    # incremental: nothing changed -> nothing re-chunked
    assert rag.build(str(repo), embed=False)["changed"] == 0
