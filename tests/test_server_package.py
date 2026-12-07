"""lulu-arc install gets the server from the pinned public package: sha256-checked, unpacked into ~/.whissle/src."""
import hashlib
import io
import json
import tarfile

import pytest

from lulu_arc import cli


def _pkg(tmp_path, entries):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in entries.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tar.addfile(ti, io.BytesIO(data))
    p = tmp_path / "pkg.tar.gz"
    p.write_bytes(buf.getvalue())
    return {"name": "whissle-model-server", "version": "0.1.0", "commit": "abc1234", "url": p.as_uri(),
            "sha256": hashlib.sha256(buf.getvalue()).hexdigest(), "size": len(buf.getvalue())}


def test_pinned_release_is_complete():
    rel = cli._pinned()
    assert rel["url"].startswith("https://") and len(rel["sha256"]) == 64 and rel["size"] > 0 and rel["commit"]


def test_fetch_package_unpacks_and_replaces(tmp_path, monkeypatch):
    src = tmp_path / "src" / "whissle-model-server"
    monkeypatch.setattr(cli, "WMS_SRC", src)
    (src / "old").mkdir(parents=True)
    rel = _pkg(tmp_path, {"whissle-model-server/wms/install.py": b"#", "whissle-model-server/RELEASE.json":
                          json.dumps({"commit": "abc1234"}).encode()})
    repo = cli.fetch_package(rel)
    assert repo == src / "wms" and (repo / "install.py").exists() and not (src / "old").exists()
    assert cli._package_commit() == "abc1234"


def test_fetch_package_rejects_bad_checksum(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "WMS_SRC", tmp_path / "src" / "whissle-model-server")
    rel = {**_pkg(tmp_path, {"whissle-model-server/wms/install.py": b"#"}), "sha256": "0" * 64}
    with pytest.raises(IOError, match="sha256"):
        cli.fetch_package(rel)
    assert not cli.WMS_SRC.exists()


def test_fetch_package_rejects_path_escape(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "WMS_SRC", tmp_path / "src" / "whissle-model-server")
    rel = _pkg(tmp_path, {"whissle-model-server/wms/install.py": b"#", "../evil": b"x"})
    with pytest.raises(IOError, match="unsafe"):
        cli.fetch_package(rel)
    assert not (tmp_path / "evil").exists()
