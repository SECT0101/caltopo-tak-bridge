"""The infra-TAK module's Manual Update: an uploaded update file is checked before anything in it is used, put in
place of the code, and built; a failed build puts the code that was there back."""
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
COMMIT = "c" * 40
COMPOSE = b"name: caltopo-tak-bridge\nservices: {}\n"


def _module(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("caltopo_module", ROOT / "deploy" / "infra-tak" / "modules" / "caltopo.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    install = tmp_path / "caltopo-tak-bridge"
    monkeypatch.setattr(mod, "INSTALL_DIR", str(install))
    monkeypatch.setattr(mod, "BUILT_FILE", str(install / ".built-commit"))
    monkeypatch.setattr(mod, "UPLOADED_FILE", str(install / ".uploaded"))
    for name in ("_write_env", "_plog"):
        monkeypatch.setattr(mod, name, lambda *a: None)
    monkeypatch.setattr(mod, "_page_password", lambda ctx: "pw")
    monkeypatch.setattr(mod, "_proxy_secret", lambda ctx: "s")
    monkeypatch.setattr(mod, "_latest_release", lambda fresh=False: None)     # no GitHub in these tests
    return mod


def _tar(path, entries, commit=COMMIT, top="caltopo-tak-bridge"):
    """A .tar.gz shaped like git archive's: one folder, and the commit in a pax header."""
    with tarfile.open(path, "w:gz", format=tarfile.PAX_FORMAT, pax_headers={"comment": commit} if commit else {}) as tf:
        d = tarfile.TarInfo(top)
        d.type, d.mode = tarfile.DIRTYPE, 0o755
        tf.addfile(d)
        for name, data in entries.items():
            if isinstance(data, tarfile.TarInfo):
                tf.addfile(data)
                continue
            ti = tarfile.TarInfo(f"{top}/{name}" if top else name)
            ti.size, ti.mode = len(data), 0o644
            tf.addfile(ti, io.BytesIO(data))
    return str(path)


def _bridge(**extra):
    files = {"docker-compose.yml": COMPOSE, "Dockerfile": b"FROM python\n", "requirements.lock": b"x==1\n",
             "caltopo_tak_bridge/__init__.py": b"NEW = True\n", "caltopo_tak_setup/__init__.py": b"",
             "new-only.txt": b"new\n"}
    files.update(extra)
    return files


def _installed(install):
    """A deployed module folder: a git checkout with its private .env and the commit it was built from."""
    (install / ".git").mkdir(parents=True)
    (install / ".git" / "HEAD").write_text("ref\n")
    (install / ".env").write_text("SECRET=1\n")
    (install / ".built-commit").write_text("a" * 40 + "\n")
    (install / "docker-compose.yml").write_bytes(COMPOSE)
    (install / "caltopo_tak_bridge").mkdir()
    (install / "caltopo_tak_bridge" / "__init__.py").write_text("OLD = True\n")
    (install / "old-only.txt").write_text("old\n")


def _ctx(settings, compose_fails=()):
    calls = []

    def compose(d, action, timeout):
        calls.append(action)
        return (1, "it went wrong\nno space left on device") if action.split()[0] in compose_fails else (0, "ok")
    return {"_broker_compose": compose, "load_settings": lambda: dict(settings),
            "save_settings": settings.update}, calls


def test_an_uploaded_update_file_is_put_in_place_built_and_named_on_the_page(tmp_path, monkeypatch):
    mod = _module(tmp_path, monkeypatch)
    install = tmp_path / "caltopo-tak-bridge"
    _installed(install)
    monkeypatch.setattr(mod, "_wait_healthy", lambda ctx: True)
    published = []
    monkeypatch.setattr(mod, "_publish", lambda ctx, s: published.append(s))
    settings = {}
    ctx, calls = _ctx(settings)
    upload = _tar(tmp_path / "up.tar.gz", _bridge())
    mod._update.update({"running": True, "log": []})
    mod._run_upload(ctx, upload, "caltopo-tak-bridge-update49.tar.gz")

    log = mod._update["log"]
    assert mod._update["complete"] and not mod._update["error"], log
    assert [line for line in log if line.startswith("━━━")] == [
        "━━━ Step 1/5: Checking the update file caltopo-tak-bridge-update49.tar.gz ━━━",
        "━━━ Step 2/5: Putting the new code in place ━━━",
        "━━━ Step 3/5: Building and restarting the containers (a few minutes) ━━━",
        "━━━ Step 4/5: Waiting for both containers to report healthy ━━━",
        "━━━ Step 5/5: Publishing the setup page ━━━"]
    assert "commit ccccccc" in log[1]
    assert calls == ["build --pull --no-cache", "up -d"]
    assert (install / "caltopo_tak_bridge" / "__init__.py").read_text() == "NEW = True\n"
    assert (install / "new-only.txt").exists() and not (install / "old-only.txt").exists()
    assert (install / ".env").read_text() == "SECRET=1\n" and (install / ".git" / "HEAD").exists()
    assert (install / ".built-commit").read_text().strip() == COMMIT
    assert json.loads((install / ".uploaded").read_text())["file"] == "caltopo-tak-bridge-update49.tar.gz"
    assert settings["caltopo_commit_sha"] == "ccccccc" and published
    assert not os.path.exists(upload)
    assert not os.path.exists(str(install) + ".upload-new") and not os.path.exists(str(install) + ".upload-old")

    info = mod.get_version_info({})
    assert info["uploaded"]["file"] == "caltopo-tak-bridge-update49.tar.gz" and info["commit"] == "ccccccc"
    assert not info["unfinished_update"] and info["update_available"] is False    # no release on GitHub here
    monkeypatch.setattr(mod, "_latest_release", lambda fresh=False: {"tag": "v1.0.1", "version": "1.0.1", "commit": "b" * 40})
    info = mod.get_version_info({})
    assert info["update_available"] and info["latest"] == "1.0.1"     # Update offers GitHub's newest release


def test_a_failed_build_puts_the_code_that_was_there_back(tmp_path, monkeypatch):
    mod = _module(tmp_path, monkeypatch)
    install = tmp_path / "caltopo-tak-bridge"
    _installed(install)
    ctx, calls = _ctx({}, compose_fails=("build",))
    mod._update.update({"running": True, "log": []})
    mod._run_upload(ctx, _tar(tmp_path / "up.tar.gz", _bridge()), "update.tar.gz")

    log = mod._update["log"]
    assert mod._update["error"] and "the code that was there is back in place" in mod._update["error"]
    assert "  no space left on device" in log and log[-1].startswith("✗ Update failed")
    assert calls == ["build --pull --no-cache"]
    assert (install / "caltopo_tak_bridge" / "__init__.py").read_text() == "OLD = True\n"
    assert (install / "old-only.txt").exists() and not (install / "new-only.txt").exists()
    assert not (install / ".uploaded").exists() and (install / ".env").exists()
    assert (install / ".built-commit").read_text().strip() == "a" * 40
    assert not os.path.exists(str(install) + ".upload-old")


def test_containers_that_dont_become_healthy_leave_the_update_unfinished(tmp_path, monkeypatch):
    mod = _module(tmp_path, monkeypatch)
    install = tmp_path / "caltopo-tak-bridge"
    _installed(install)
    monkeypatch.setattr(mod, "_wait_healthy", lambda ctx: False)
    monkeypatch.setattr(mod, "_not_healthy", lambda ctx: RuntimeError("not healthy"))
    ctx, _ = _ctx({})
    mod._update.update({"running": True, "log": []})
    mod._run_upload(ctx, _tar(tmp_path / "up.tar.gz", _bridge(), commit=""), "update.tar.gz")
    assert mod._update["error"] == "not healthy"
    assert (install / "new-only.txt").exists()                   # the containers run the new build now
    info = mod.get_version_info({})
    assert info["uploaded"]["file"] == "update.tar.gz" and info["unfinished_update"] and info["version"] is None


def _symlink():
    ti = tarfile.TarInfo("caltopo-tak-bridge/link")
    ti.type, ti.linkname = tarfile.SYMTYPE, "/etc/passwd"
    return ti


def _hardlink():
    ti = tarfile.TarInfo("caltopo-tak-bridge/hard")
    ti.type, ti.linkname = tarfile.LNKTYPE, "caltopo-tak-bridge/Dockerfile"
    return ti


@pytest.mark.parametrize("entries, top, why", [
    (_bridge(link=_symlink()), "caltopo-tak-bridge", "link or a special file"),
    (_bridge(hard=_hardlink()), "caltopo-tak-bridge", "link or a special file"),
    (_bridge(**{"../escape.txt": b"x"}), "caltopo-tak-bridge", "points outside its folder"),
    (_bridge(**{".git/config": b"x"}), "caltopo-tak-bridge", "has .git in it"),
    (_bridge(**{".env": b"x"}), "caltopo-tak-bridge", "has .env in it"),
    (_bridge(**{"docker-compose.yml": b"name: something-else\n"}), "caltopo-tak-bridge", "not named caltopo-tak-bridge"),
    ({"README.md": b"hello"}, "caltopo-tak-bridge", "it is not the CalTopo TAK Bridge"),
    (_bridge(), "", "not all in one folder"),
])
def test_an_update_file_that_isnt_the_bridges_code_is_refused_before_anything_changes(tmp_path, monkeypatch, entries, top, why):
    mod = _module(tmp_path, monkeypatch)
    install = tmp_path / "caltopo-tak-bridge"
    _installed(install)
    before = sorted(str(p.relative_to(install)) for p in install.rglob("*"))
    if top:
        path = _tar(tmp_path / "bad.tar.gz", entries, top=top)
    else:          # files with no folder around them
        path = str(tmp_path / "bad.tar.gz")
        with tarfile.open(path, "w:gz") as tf:
            for name, data in entries.items():
                ti = tarfile.TarInfo(name)
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
    ctx, calls = _ctx({})
    mod._update.update({"running": True, "log": []})
    mod._run_upload(ctx, path, "bad.tar.gz")
    assert why in mod._update["error"] and "bad.tar.gz was not used" in mod._update["error"]
    assert calls == [] and not os.path.exists(path)
    assert sorted(str(p.relative_to(install)) for p in install.rglob("*")) == before
    assert not (tmp_path / "escape.txt").exists()


def test_a_file_that_isnt_a_tar_gz_is_refused(tmp_path, monkeypatch):
    mod = _module(tmp_path, monkeypatch)
    _installed(tmp_path / "caltopo-tak-bridge")
    path = tmp_path / "x.tar.gz"
    path.write_bytes(b"PK\x03\x04 this is a zip")
    ctx, calls = _ctx({})
    mod._update.update({"running": True, "log": []})
    mod._run_upload(ctx, str(path), "x.tar.gz")
    assert "x.tar.gz was not used" in mod._update["error"] and calls == []


@pytest.mark.skipif(not shutil.which("git"), reason="needs git")
def test_update_after_an_upload_puts_the_release_back_exactly(tmp_path, monkeypatch):
    """Update checks out GitHub's newest release; the files an upload added, and its note, go too. The .env and
    .built-commit stay (the repository's .gitignore names both)."""
    mod = _module(tmp_path, monkeypatch)
    origin = tmp_path / "origin"
    origin.mkdir()
    git = ["git", "-C", str(origin), "-c", "user.name=t", "-c", "user.email=t@example.org"]
    subprocess.run(["git", "init", "-q", str(origin)], check=True)
    (origin / ".gitignore").write_text(".env\n.built-commit\n")
    (origin / "caltopo_tak_bridge").mkdir()
    (origin / "caltopo_tak_bridge" / "__init__.py").write_text('__version__ = "1.0.1"\n')
    (origin / "app.py").write_text("release\n")
    subprocess.run(git + ["add", "-A"], check=True)
    subprocess.run(git + ["commit", "-q", "-m", "release"], check=True)
    subprocess.run(git + ["tag", "-a", "-m", "v1.0.1", "v1.0.1"], check=True)
    sha = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    (origin / "app.py").write_text("later\n")
    subprocess.run(git + ["commit", "-q", "-am", "later"], check=True)
    monkeypatch.setattr(mod, "REPO", "file://" + str(origin))
    assert mod._tag_commit("v1.0.1") == sha and mod._tag_commit("v9.9.9") == ""   # git ls-remote: the tagged commit
    install = tmp_path / "caltopo-tak-bridge"
    subprocess.run(["git", "clone", "-q", "--depth=1", "file://" + str(origin), str(install)], check=True)
    (install / "app.py").write_text("uploaded\n")
    (install / "added-by-upload.py").write_text("x\n")
    (install / ".uploaded").write_text(json.dumps({"file": "u.tar.gz", "sha256": "0" * 64, "commit": ""}))
    (install / ".env").write_text("SECRET=1\n")
    (install / ".built-commit").write_text("upload-0000\n")
    mod._checkout_release({"tag": "v1.0.1", "version": "1.0.1", "commit": sha})
    assert (install / "app.py").read_text() == "release\n"
    assert not (install / "added-by-upload.py").exists() and not (install / ".uploaded").exists()
    assert (install / ".env").exists() and (install / ".built-commit").exists()
    info = mod.get_version_info({})
    assert info["uploaded"] is None and info["version"] == "1.0.1" and info["commit"] == sha[:7]

    with pytest.raises(RuntimeError, match="but GitHub said"):       # git and GitHub must agree on the commit
        mod._checkout_release({"tag": "v1.0.1", "version": "1.0.1", "commit": "d" * 40})
    assert subprocess.run(["git", "-C", str(install), "rev-parse", "HEAD"], capture_output=True,
                          text=True).stdout.strip() == sha


def test_the_page_uploads_with_its_own_header_and_shows_the_same_update_log():
    page = (ROOT / "deploy" / "infra-tak" / "templates" / "caltopo.html").read_text(encoding="utf-8")
    # the file upload is its own Manual Update box, as TAK Server's upgrade upload is
    assert "Manual Update" in page and 'class="upload-area"' in page
    assert re.search(r'<button class="btn btn-primary" id="uploadBtn" onclick="startUpload\(\)" disabled>Upload and update</button>', page)
    assert "xhr.open('POST', '/api/caltopo/upload', true)" in page
    assert "xhr.setRequestHeader('X-CalTopo-Upload', '1')" in page and "pollUpdate()" in page
    src = (ROOT / "deploy" / "infra-tak" / "modules" / "caltopo.py").read_text(encoding="utf-8")
    assert "request.headers.get('X-CalTopo-Upload') != '1'" in src
    assert "'/api/caltopo/upload'" in src
