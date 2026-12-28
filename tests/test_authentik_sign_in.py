"""Behind infra-TAK, Authentik is the sign-in: the setup page asks for no password of its own there.

Caddy copies the Authentik user name to the page, and adds a secret header only after Authentik let the visitor
through. The page believes the name only with that secret, and only from the trusted proxy. Without
SETUP_PROXY_AUTH_SHA256 (Windows, plain Docker) nothing changes: the page asks for its own password."""
import asyncio
import hashlib
import json
import logging
import re
import secrets

import yaml
from aiohttp.test_utils import TestClient, TestServer

from caltopo_tak_setup import auth
from caltopo_tak_setup import web as w

SECRET = secrets.token_hex(32)
DIGEST = hashlib.sha256(SECRET.encode()).hexdigest()


def _page(tmp_path, monkeypatch, digest=DIGEST, proxies="127.0.0.1/32,::1/128", password=True):
    if digest is None:
        monkeypatch.delenv("SETUP_PROXY_AUTH_SHA256", raising=False)
    else:
        monkeypatch.setenv("SETUP_PROXY_AUTH_SHA256", digest)
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {"host": "x", "channels": {"main": {}}}}),
                                          encoding="utf-8")
    if password:
        (tmp_path / "setup-page.json").write_text(json.dumps({"password_hash": auth.hash_password("correct horse 1")}))
    return w.Page(tmp_path / "config.yaml", proxies=proxies)


def _through_caddy(user="admin", secret=SECRET):
    h = {"X-Authentik-Username": user}
    if secret is not None:
        h["X-Caltopo-Proxy-Auth"] = secret
    return h


def _run(page, steps):
    async def go():
        async with TestClient(TestServer(w.make_app(page))) as c:
            await steps(c)
    asyncio.run(go())


def _cookie(resp):
    m = re.search(r"caltopo_setup=([^;]+)", resp.headers.get("Set-Cookie", ""))
    return m.group(1) if m else ""


def test_signed_in_to_authentik_is_enough_with_the_proxys_secret(tmp_path, monkeypatch, caplog):
    page = _page(tmp_path, monkeypatch)
    caplog.set_level(logging.INFO)

    async def steps(c):
        r = await c.get("/status", headers=_through_caddy(), allow_redirects=False)
        assert r.status == 200
        cookie = _cookie(r)
        assert cookie and "Secure" in r.headers["Set-Cookie"] and "HttpOnly" in r.headers["Set-Cookie"]
        assert any("signed in through Authentik as admin" in m.getMessage() for m in caplog.records)
        # The password form is skipped too.
        r = await c.get("/login", headers=_through_caddy(), allow_redirects=False)
        assert r.status == 302 and r.headers["Location"] == "/status"
        # The same session carries on: no new sign-in for each page.
        before = sum("signed in through Authentik" in m.getMessage() for m in caplog.records)
        r = await c.get("/maps", headers={**_through_caddy(), "Cookie": f"caltopo_setup={cookie}"},
                        allow_redirects=False)
        assert r.status == 200 and not _cookie(r)
        assert sum("signed in through Authentik" in m.getMessage() for m in caplog.records) == before
    _run(page, steps)


def test_a_user_name_without_the_right_secret_gets_the_password_form(tmp_path, monkeypatch):
    page = _page(tmp_path, monkeypatch)

    async def steps(c):
        for headers in (_through_caddy(secret=None), _through_caddy(secret="wrong"), _through_caddy(secret=""),
                        _through_caddy(secret=SECRET.upper()), _through_caddy(user=""),
                        _through_caddy(user="x" * 151)):
            r = await c.get("/status", headers=headers, allow_redirects=False)
            assert r.status == 302 and r.headers["Location"] == "/login", headers
    _run(page, steps)


def test_odd_user_names_arent_believed(tmp_path, monkeypatch):
    """A name with control characters can't come from Authentik. (The test client refuses to send one, so the
    check is called directly.)"""
    from unittest import mock

    from aiohttp.test_utils import make_mocked_request

    page = _page(tmp_path, monkeypatch)
    app = w.make_app(page)
    transport = mock.Mock()
    transport.get_extra_info.return_value = ("127.0.0.1", 40000)
    for name, believed in (("admin", "admin"), ("ad\x7fmin", ""), ("ad\tmin", ""), ("  admin  ", "admin")):
        req = make_mocked_request("GET", "/status", headers=_through_caddy(name), app=app, transport=transport)
        assert w.proxy_user(req) == believed, name


def test_the_secret_counts_only_from_the_trusted_proxy(tmp_path, monkeypatch):
    page = _page(tmp_path, monkeypatch, proxies="10.0.0.0/8")

    async def steps(c):
        r = await c.get("/status", headers=_through_caddy(), allow_redirects=False)
        assert r.status == 302 and r.headers["Location"] == "/login"
    _run(page, steps)


def test_without_the_setting_the_page_keeps_its_own_password(tmp_path, monkeypatch):
    """Windows and plain Docker: no SETUP_PROXY_AUTH_SHA256, so the headers mean nothing."""
    page = _page(tmp_path, monkeypatch, digest=None)

    async def steps(c):
        r = await c.get("/status", headers=_through_caddy(), allow_redirects=False)
        assert r.status == 302 and r.headers["Location"] == "/login"
    _run(page, steps)


def test_a_bad_setting_is_ignored_and_said(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.ERROR)
    assert not _page(tmp_path, monkeypatch, digest="not-hex").proxy_auth
    assert any("isn't 64 hex characters" in m.getMessage() for m in caplog.records)
    # Without a trusted proxy the name could come from anyone who reaches the page.
    assert not _page(tmp_path, monkeypatch, proxies="").proxy_auth
    assert any("SETUP_TRUSTED_PROXIES isn't" in m.getMessage() for m in caplog.records)


def test_no_page_password_is_needed_at_all(tmp_path, monkeypatch):
    page = _page(tmp_path, monkeypatch, password=False)

    async def steps(c):
        r = await c.get("/status", headers=_through_caddy(), allow_redirects=False)
        assert r.status == 200
        # Opened without Authentik, the page still asks for a password to be chosen on the server first.
        r = await c.get("/status", allow_redirects=False)
        assert r.status == 302 and r.headers["Location"] == "/first"
    _run(page, steps)


def test_forms_still_need_the_sessions_check_and_sign_out_goes_to_authentik(tmp_path, monkeypatch):
    page = _page(tmp_path, monkeypatch)

    async def steps(c):
        r = await c.get("/status", headers=_through_caddy(), allow_redirects=False)
        cookie = _cookie(r)
        token = re.search(r'name="csrf" value="([^"]+)"', await r.text()).group(1)
        h = {**_through_caddy(), "Cookie": f"caltopo_setup={cookie}",
             "Origin": f"http://{c.server.host}:{c.server.port}"}
        r = await c.post("/logout", data={"csrf": "made-up"}, headers=h, allow_redirects=False)
        assert r.status == 403
        r = await c.post("/logout", data={"csrf": token}, headers=h, allow_redirects=False)
        assert r.status == 302 and r.headers["Location"] == "/outpost.goauthentik.io/sign_out"
        # A form posted from another web site is still refused, signed in or not.
        r = await c.post("/logout", data={"csrf": token}, headers={**h, "Origin": "https://evil.example"},
                         allow_redirects=False)
        assert r.status == 403
    _run(page, steps)


def test_one_persons_session_isnt_anothers(tmp_path, monkeypatch, caplog):
    page = _page(tmp_path, monkeypatch)
    caplog.set_level(logging.INFO)

    async def steps(c):
        r = await c.get("/status", headers=_through_caddy("admin"), allow_redirects=False)
        cookie = _cookie(r)
        r = await c.get("/status", headers={**_through_caddy("other"), "Cookie": f"caltopo_setup={cookie}"},
                        allow_redirects=False)
        assert r.status == 200 and _cookie(r) and _cookie(r) != cookie
        assert any("signed in through Authentik as other" in m.getMessage() for m in caplog.records)
    _run(page, steps)


# --- the infra-TAK module's half ------------------------------------------------------------------------

def _module():
    import importlib.util
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    spec = importlib.util.spec_from_file_location("caltopo_module", root / "deploy" / "infra-tak" / "modules" / "caltopo.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_module_makes_the_secret_once_and_gives_the_page_only_its_hash(tmp_path, monkeypatch):
    mod = _module()
    monkeypatch.setattr(mod, "INSTALL_DIR", str(tmp_path))
    settings = {}
    ctx = {"load_settings": lambda: dict(settings), "save_settings": lambda s: (settings.clear(), settings.update(s))}
    secret = mod._proxy_secret(ctx)
    assert re.fullmatch(r"[0-9a-f]{64}", secret) and settings[mod.S_PROXY_SECRET] == secret
    assert mod._proxy_secret(ctx) == secret                   # kept, so Caddy and the page keep agreeing
    mod._write_env("a page password", secret)
    env = (tmp_path / ".env").read_text()
    assert f"SETUP_PROXY_AUTH_SHA256={hashlib.sha256(secret.encode()).hexdigest()}\n" in env
    assert secret not in env and "a page password" not in env
    assert (tmp_path / ".env").stat().st_mode & 0o077 == 0
    assert mod.S_PROXY_SECRET in mod.SETTINGS_KEYS            # Remove takes it out of the console's settings


def _infratak_probe_run(answers):
    """infra-TAK's probe_run (app.py _probe_run): subprocess.run with capture_output, so stdout is bytes unless the
    caller asks for text, as infra-TAK's own modules do."""
    import subprocess

    def probe_run(args, **kw):
        out = answers(args)
        if not (kw.get("text") or kw.get("universal_newlines")):
            out = out.encode()
        return subprocess.CompletedProcess(args, 0, out, b"" if isinstance(out, bytes) else "")
    return probe_run


def test_the_module_reads_infra_taks_probe_answers_as_text(monkeypatch):
    """Before: the module asked infra-TAK's probe_run without text=True, got b'healthy', and waited out a deploy of
    two healthy containers until it failed ("did not become healthy"). detect() missed the running bridge too."""
    mod = _module()
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    settings = {}
    ctx = {"probe_run": _infratak_probe_run(lambda a: "healthy\n" if "{{.State.Health.Status}}" in a else
                                            "true\n" if "{{.State.Running}}" in a else "line one\nline two\n"),
           "load_settings": lambda: dict(settings), "save_settings": lambda s: (settings.clear(), settings.update(s))}
    assert mod._wait_healthy(ctx, seconds=1)
    assert mod.detect(ctx) == {"installed": True, "running": True}
    assert "healthy" in str(mod._not_healthy(ctx)) and "docker logs" in str(mod._not_healthy(ctx))
    # The console's Logs card, through the module's own route, registered the way infra-TAK registers it.
    import importlib.util
    import sys
    import types
    from pathlib import Path
    views = {}
    pkg = types.ModuleType("itakmods")
    pkg.__path__ = []
    pkg.register_module = lambda d: views.update({r["endpoint"]: r["view"] for r in d["extra_routes"]})
    flask = types.ModuleType("flask")
    flask.jsonify = lambda o: o
    flask.request = None
    monkeypatch.setitem(sys.modules, "itakmods", pkg)
    monkeypatch.setitem(sys.modules, "flask", flask)
    path = Path(__file__).resolve().parent.parent / "deploy" / "infra-tak" / "modules" / "caltopo.py"
    spec = importlib.util.spec_from_file_location("itakmods.caltopo", path)
    mod2 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod2)
    mod2.register(ctx)
    lines = views["caltopo_logs"]()["lines"]
    assert lines[-1] == "setup: line two" and not any("b'" in ln for ln in lines)
