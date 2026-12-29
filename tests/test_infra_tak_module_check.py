"""Checking the infra-TAK module against infra-TAK's own code, before its first test on a real
infra-TAK server."""
import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _module():
    spec = importlib.util.spec_from_file_location("caltopo_module", ROOT / "deploy" / "infra-tak" / "modules" / "caltopo.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _ctx(calls, env, made=True):
    return {
        "generate_caddyfile": lambda s: calls.append("caddy"),
        "_caddy_reload": lambda plog=None: calls.append("reload") or True,
        "_get_authentik_env_value": lambda s, key: env.get(key),
        "_ensure_authentik_caltopo_app": lambda fqdn, ak_token, plog=None, settings=None:
            calls.append(("authentik", fqdn, ak_token, settings is not None)) or made,
    }


def test_the_authentik_sign_in_gets_the_domain_and_an_access_key():
    """Before: the module asked for the Authentik app with neither the server's domain nor an Authentik
    access key, which infra-TAK's own modules (TAK Video Restreamer) always pass, so no app was made."""
    mod = _module()
    calls = []
    mod._publish(_ctx(calls, {"AUTHENTIK_TOKEN": "t1"}), {"fqdn": " example.org "})
    assert calls == ["caddy", "reload", ("authentik", "example.org", "t1", True)]

    calls.clear()
    mod._publish(_ctx(calls, {"AUTHENTIK_BOOTSTRAP_TOKEN": "t2"}), {"fqdn": "example.org"})
    assert calls[-1] == ("authentik", "example.org", "t2", True)


def test_deploy_stops_when_the_sign_in_could_not_be_set_up():
    """Before: Deploy said "Done" even when the page could not be limited to Authentik's admins."""
    with pytest.raises(RuntimeError, match="couldn't be set up in Authentik"):
        _module()._publish(_ctx([], {"AUTHENTIK_TOKEN": "t1"}, made=False), {"fqdn": "example.org"})


def test_no_authentik_key_or_domain_skips_the_sign_in_setup():
    mod = _module()
    for env, settings in (({}, {"fqdn": "example.org"}), ({"AUTHENTIK_TOKEN": "t1"}, {"fqdn": ""}), ({"AUTHENTIK_TOKEN": "t1"}, {})):
        calls = []
        mod._publish(_ctx(calls, env), settings)
        assert calls == ["caddy", "reload"]


def test_the_page_watches_the_deploy_where_infra_tak_reports_it():
    """Before: the page polled /api/caltopo/deploy-status, which infra-TAK doesn't have. infra-TAK's module
    registry reports a deploy at /api/<key>/log, as {running, complete, error, entries}."""
    page = (ROOT / "deploy" / "infra-tak" / "templates" / "caltopo.html").read_text(encoding="utf-8")
    assert "deploy-status" not in page
    assert "fetch('/api/caltopo/log')" in page and "d.entries" in page
    # infra-TAK's base page doesn't style cards and buttons: each module page brings its own, as MeshRelay's does
    assert ".card{" in page and ".btn{" in page
    # the page password reaches the script as a JSON string, never as raw HTML
    assert "{{ (caltopo_page_pass or '')|tojson }}" in page


def _installed_version(tmp_path, monkeypatch, mod, version="1.0.0", head="a" * 40):
    install = tmp_path / "caltopo-tak-bridge"
    (install / "caltopo_tak_bridge").mkdir(parents=True)
    (install / "caltopo_tak_bridge" / "__init__.py").write_text(f'"""x"""\n__version__ = "{version}"\n')
    monkeypatch.setattr(mod, "INSTALL_DIR", str(install))
    monkeypatch.setattr(mod, "BUILT_FILE", str(install / ".built-commit"))
    monkeypatch.setattr(mod, "UPLOADED_FILE", str(install / ".uploaded"))
    monkeypatch.setattr(mod, "_head", lambda: head)
    return install


def _release(version, commit="b" * 40):
    return {"tag": "v" + version, "version": version, "commit": commit}


def test_update_offers_githubs_newest_release_and_never_an_older_one(tmp_path, monkeypatch):
    """The page's Update button and the console's card: what GitHub's newest release is, against the version the
    code in the module's folder says it is."""
    mod = _module()
    _installed_version(tmp_path, monkeypatch, mod)
    rel = {}
    monkeypatch.setattr(mod, "_latest_release", lambda fresh=False: rel.get("now"))

    rel["now"] = _release("1.1.0")
    info = mod.get_version_info({})
    assert info["update_available"] and info["latest"] == "1.1.0" and info["latest_tag"] == "v1.1.0"
    assert info["version"] == "1.0.0" and info["commit"] == "aaaaaaa"    # the console's cards add the "v"
    assert info["channel"] == "release" and info["check_problem"] is None and not info["ahead"]

    rel["now"] = _release("1.0.0", commit="a" * 40)                     # the release this server runs
    assert mod.get_version_info({})["update_available"] is False
    rel["now"] = _release("1.0.0")                                       # same number, other code (a test build)
    assert mod.get_version_info({})["update_available"] is True
    rel["now"] = _release("0.9.9")                                       # older: never offered
    info = mod.get_version_info({})
    assert info["update_available"] is False and info["ahead"]

    rel["now"] = None
    mod._release["why"] = "no-release"
    info = mod.get_version_info({})
    assert info["update_available"] is False and info["latest"] is None
    assert "none is published yet, or the repository is private" in info["check_problem"]

    mod._note_built("c" * 40)                                            # the code moved, its build didn't finish
    assert mod.get_version_info({})["unfinished_update"]
    mod._note_built("a" * 40)
    assert not mod.get_version_info({})["unfinished_update"]


def _github(monkeypatch, mod, tag="v1.1.0", says="1.1.0", commit="b" * 40, redirect=True, status=None):
    import urllib.error
    asked = []

    def get(url, method="GET", timeout=8):
        asked.append(url)
        if status:
            raise urllib.error.HTTPError(url, status, "no", {}, None)
        if url.endswith("/releases/latest") and "api.github.com" not in url:
            return ((f"https://github.com/SECT0101/caltopo-tak-bridge/releases/tag/{tag}" if redirect
                     else "https://github.com/SECT0101/caltopo-tak-bridge/releases"), b"")
        if "api.github.com" in url:
            return url, ('{"tag_name": "%s"}' % tag).encode()
        if url.endswith("/caltopo_tak_bridge/__init__.py"):
            return url, f'__version__ = "{says}"\n'.encode()
        raise AssertionError(url)
    monkeypatch.setattr(mod, "_http_get", get)
    monkeypatch.setattr(mod, "_tag_commit", lambda t: commit)
    monkeypatch.setattr(mod, "_plog", lambda msg: None)
    return asked


def test_the_github_check_copies_infra_taks_remote_assist_check(monkeypatch):
    mod = _module()
    asked = _github(monkeypatch, mod)
    assert mod._latest_release() == {"tag": "v1.1.0", "version": "1.1.0", "commit": "b" * 40}
    assert asked[0] == "https://github.com/SECT0101/caltopo-tak-bridge/releases/latest"
    assert asked[1] == "https://raw.githubusercontent.com/SECT0101/caltopo-tak-bridge/refs/tags/v1.1.0/caltopo_tak_bridge/__init__.py"
    assert mod._latest_release() and len(asked) == 2                    # remembered for 30 minutes
    mod._latest_release(fresh=True)                                      # Check and Update ask again
    assert len(asked) == 4

    _github(monkeypatch, mod, redirect=False)                            # the API, when the redirect says nothing
    assert mod._latest_release(fresh=True)["tag"] == "v1.1.0"
    _github(monkeypatch, mod, says="1.0.9")                              # the tag's code must say the same version
    assert mod._latest_release(fresh=True) is None and mod._release["why"] == "bad-release"
    _github(monkeypatch, mod, tag="v1.1.0-beta.1")                       # only plain vX.Y.Z
    assert mod._latest_release(fresh=True) is None and mod._release["why"] == "bad-release"
    _github(monkeypatch, mod, status=404)                                # none published, or a private repository
    assert mod._latest_release(fresh=True) is None and mod._release["why"] == "no-release"
    _github(monkeypatch, mod, status=503)
    assert mod._latest_release(fresh=True) is None and mod._release["why"] == "unreachable"
    assert "couldn't reach GitHub" in mod._why_no_release()
    _github(monkeypatch, mod, commit="")                                 # git couldn't say which commit
    assert mod._latest_release(fresh=True) is None and mod._release["why"] == "unreachable"


def _update_ctx(record, compose_result=(0, "ok")):
    return {"_broker_compose": lambda d, action, timeout: compose_result,
            "load_settings": lambda: {}, "save_settings": lambda s: record.append(("saved", s)),
            "mod_result_start": lambda *a: record.append(("start",) + a),
            "tracked_finish": lambda key, status, log, exc=None: record.append(("finish", key, status["error"], list(log)))}


def _quiet_update(monkeypatch, mod):
    for name, value in (("_write_env", lambda *a: None), ("_page_password", lambda ctx: "pw"),
                        ("_proxy_secret", lambda ctx: "s"), ("_plog", lambda msg: None)):
        monkeypatch.setattr(mod, name, value)
    mod._update.update({"running": True, "complete": False, "error": False, "log": [], "finished": None})


def test_an_update_logs_its_steps_and_is_recorded_where_infra_tak_keeps_module_results(tmp_path, monkeypatch):
    mod = _module()
    _installed_version(tmp_path, monkeypatch, mod)
    _quiet_update(monkeypatch, mod)
    mod._release.update(release=_release("1.1.0"))                      # what the page's last check found
    monkeypatch.setattr(mod, "_latest_release", lambda fresh=False: _release("1.1.0"))
    checked_out = []
    monkeypatch.setattr(mod, "_checkout_release", checked_out.append)
    record = []
    mod._run_update_recorded(_update_ctx(record, (1, "step 7/9 failed\nno space left on device")))
    assert checked_out == [_release("1.1.0")]
    assert record[0] == ("start", "caltopo", "update", "1.0.0", "1.1.0")
    assert record[1][:2] == ("finish", "caltopo") and "docker compose build failed" in record[1][2]
    log = record[1][3]
    assert log[0] == "━━━ Step 1/5: Asking GitHub for the newest CalTopo TAK Bridge release ━━━"
    assert "✓ The newest release is v1.1.0 (commit bbbbbbb)" in log and "━━━ Step 2/5: Fetching v1.1.0 ━━━" in log
    assert "  no space left on device" in log                       # what compose said, on the page
    assert log[-1].startswith("✗ Update failed")
    assert mod._update["running"] is False and mod._update["finished"]
    assert not (tmp_path / "caltopo-tak-bridge" / ".built-commit").exists()     # a failed build isn't noted as built


def test_an_update_that_works_notes_the_release_it_built(tmp_path, monkeypatch):
    mod = _module()
    install = _installed_version(tmp_path, monkeypatch, mod)
    _quiet_update(monkeypatch, mod)
    monkeypatch.setattr(mod, "_latest_release", lambda fresh=False: _release("1.1.0"))
    monkeypatch.setattr(mod, "_checkout_release", lambda rel: None)
    monkeypatch.setattr(mod, "_wait_healthy", lambda ctx: True)
    monkeypatch.setattr(mod, "_publish", lambda ctx, s: None)
    record = []
    mod._run_update(_update_ctx(record))
    assert mod._update["complete"] and not mod._update["error"]
    assert mod._update["log"][-1] == "✓ CalTopo Bridge updated to v1.1.0 (bbbbbbb)"
    assert (install / ".built-commit").read_text().strip() == "b" * 40
    assert ("saved", {"caltopo_commit_sha": "bbbbbbb"}) in record


def test_update_changes_nothing_without_a_release_or_for_an_older_one(tmp_path, monkeypatch):
    mod = _module()
    _installed_version(tmp_path, monkeypatch, mod, version="1.2.0")
    _quiet_update(monkeypatch, mod)
    monkeypatch.setattr(mod, "_checkout_release", lambda rel: (_ for _ in ()).throw(AssertionError("changed")))
    monkeypatch.setattr(mod, "_latest_release", lambda fresh=False: None)
    mod._release["why"] = "no-release"
    mod._run_update(_update_ctx([]))
    assert "(none is published yet, or the repository is private). Nothing was changed." in mod._update["error"]

    mod._update.update({"running": True, "complete": False, "error": False, "log": []})
    monkeypatch.setattr(mod, "_latest_release", lambda fresh=False: _release("1.1.0"))
    mod._run_update(_update_ctx([]))
    assert "runs version 1.2.0, which is newer than the newest release (1.1.0). Nothing was changed." in mod._update["error"]


def test_the_page_has_the_update_bar_log_icon_and_container_logs_like_infra_taks_other_apps():
    page = (ROOT / "deploy" / "infra-tak" / "templates" / "caltopo.html").read_text(encoding="utf-8")
    assert "Update Now" not in page and 'id="updateCard"' in page and "last_update_result('caltopo')" in page
    # Update and Check sit with Start, Restart and Stop, as on infra-TAK's Remote Assist page
    assert re.search(r"ctl\('stop'\)\">Stop</button>\s*<button class=\"btn btn-secondary\" id=\"updateBtn\" "
                     r"onclick=\"startUpdate\(\)\">&#11014; Update</button>\s*<button class=\"btn btn-secondary\" "
                     r"id=\"checkBtn\" onclick=\"checkNow\(\)\"", page)
    assert "fetch('/api/caltopo/version?fresh=1')" in page and "renderLatest({{ (caltopo_vinfo or {})|tojson }})" in page
    assert "el.innerHTML" not in page and "innerHTML" not in page.split("function renderLatest")[1].split("async function checkNow")[0]
    assert "/static/logos/caltopo-bridge-logo.png" in page and "Container Logs" in page
    assert "fetch('/api/caltopo/update-status')" in page and "(d.log||[]).join" in page
    mod = _module()
    assert mod.ICON == "/static/logos/caltopo-bridge-logo.png"
    logo = (ROOT / "deploy" / "infra-tak" / "static" / "logos" / "caltopo-bridge-logo.png").read_bytes()
    assert logo.startswith(b"\x89PNG\r\n\x1a\n") and len(logo) < 100_000
