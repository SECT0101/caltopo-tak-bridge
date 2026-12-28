"""The setup page's own protections."""
import asyncio
import json

import yaml
from aiohttp.test_utils import TestClient, TestServer

from caltopo_tak_setup import auth
from caltopo_tak_setup.web import Page, make_app


def _tag(page):
    return auth.password_tag(page.settings().get("password_hash", ""))


def _page(tmp_path):
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {"host": "x", "channels": {"main": {}}}}), encoding="utf-8")
    (tmp_path / "setup-page.json").write_text(json.dumps({"password_hash": auth.hash_password("correct horse 1")}))
    return Page(tmp_path / "config.yaml")


def test_forms_from_other_sites_are_refused_and_framing_is_blocked(tmp_path):
    async def go():
        async with TestClient(TestServer(make_app(_page(tmp_path)))) as c:
            r = await c.post("/login", data={"pw": "correct horse 1"}, headers={"Origin": "https://evil.example"},
                             allow_redirects=False)
            assert r.status == 403
            r = await c.get("/login")
            assert r.headers["X-Frame-Options"] == "DENY" and "frame-ancestors" in r.headers["Content-Security-Policy"]
            host = f"{c.server.host}:{c.server.port}"
            r = await c.post("/login", data={"pw": "correct horse 1"}, headers={"Origin": f"http://{host}"},
                             allow_redirects=False)
            assert r.status == 302 and r.headers["Location"] == "/status"
            r = await c.get("/status", allow_redirects=False)
            assert r.status == 302 and r.headers["X-Frame-Options"] == "DENY"   # redirect: test cookie is https-only
    asyncio.run(go())


def test_restart_flag_left_from_before_is_cleared(tmp_path):
    from caltopo_tak_bridge.bridge import Bridge
    from caltopo_tak_bridge.config import load_config
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {"host": "x", "channels": {"main": {}}}}), encoding="utf-8")
    (tmp_path / "bridge.restart").write_text("restart")
    b = Bridge(load_config(tmp_path / "config.yaml", check=False))
    assert b._take_restart_request() and not (tmp_path / "bridge.restart").exists()


def test_map_ids_and_channels_are_checked(tmp_path):
    from caltopo_tak_bridge.config import load_config
    page = _page(tmp_path)

    async def go():
        async with TestClient(TestServer(make_app(page))) as c:
            from caltopo_tak_setup import web as w
            s = c.server.app[w.SESSIONS]
            tok = s.start("t", _tag(page))
            csrf = s.get(tok, _tag(page))["csrf"]
            c.session.cookie_jar.update_cookies({w.COOKIE: tok})
            host = f"http://{c.server.host}:{c.server.port}"
            r = await c.post("/maps", data={"csrf": csrf, "add_id": "../../acct"}, headers={"Origin": host},
                             allow_redirects=False)
            assert r.status == 302
            r = await c.post("/maps", data={"csrf": csrf, "follow": "ABC12", "m.ABC12.channel": "nope",
                                            "m.ABC12.tak_items_from": "nope"}, headers={"Origin": host},
                             allow_redirects=False)
    asyncio.run(go())
    cfg = load_config(tmp_path / "config.yaml")   # still valid: the bad channel names weren't saved
    assert [m["id"] for m in cfg["maps"]] == ["ABC12"]
    assert cfg["maps"][0]["channel"] == "main" and cfg["maps"][0]["tak_items_from"] == ""


def test_secrets_file_is_private_and_can_be_forgotten(tmp_path):
    import os
    import sys
    from caltopo_tak_bridge.secrets import SecretStore
    st = SecretStore(tmp_path)
    st.set({"A": "1", "B": "2"})
    if sys.platform != "win32":
        assert os.stat(tmp_path / "secrets.json").st_mode & 0o077 == 0
    st.forget(["A"])
    assert st.names() == {"B"}


def test_a_typo_in_the_settings_is_explained(tmp_path):
    page = _page(tmp_path)
    (tmp_path / "config.local.yaml").write_text("maps: [\n  - id: ABC\n bad", encoding="utf-8")

    async def go():
        async with TestClient(TestServer(make_app(page))) as c:
            from caltopo_tak_setup import web as w
            s = c.server.app[w.SESSIONS]
            c.session.cookie_jar.update_cookies({w.COOKIE: s.start("t", _tag(page))})
            r = await c.get("/status", allow_redirects=False)
            return r.status, await r.text()
    status, text = asyncio.run(go())
    # the test client is http, so the https-only cookie isn't sent: a redirect to sign in is also fine
    assert status in (302, 500)
    from caltopo_tak_bridge.config import ConfigError, load_config
    try:
        load_config(tmp_path / "config.yaml")
        raise AssertionError("should not load")
    except ConfigError as e:
        assert "config.local.yaml" in str(e) and "line" in str(e)


def test_removing_a_connection_removes_its_key_but_not_a_shared_one(tmp_path):
    certs = tmp_path / "certs"
    certs.mkdir()
    for n in ("caltopo-gone.pem", "caltopo-gone.key", "caltopo-gone.key.2026-01-01-000000.old", "s.pem", "s.key"):
        (certs / n).write_text("x")
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {"host": "x", "channels": {
        "main": {"cert_file": "certs/s.pem", "key_file": "certs/s.key"},
        "other": {"cert_file": "certs/s.pem", "key_file": "certs/s.key"},
        "gone": {"cert_file": "certs/caltopo-gone.pem", "key_file": "certs/caltopo-gone.key"}}}}), encoding="utf-8")
    (tmp_path / "setup-page.json").write_text(json.dumps({"password_hash": auth.hash_password("correct horse 1")}))
    page = Page(tmp_path / "config.yaml")
    from caltopo_tak_setup import web as w

    class Req(dict):
        app = {w.PAGE: page}
    for name in ("gone", "other"):
        req = Req(form={"name": name}, token="t")
        try:
            asyncio.run(w.tak_channel_remove(req))
        except Exception:   # the redirect back to the TAK screen
            pass
    assert sorted(p.name for p in certs.iterdir()) == ["s.key", "s.pem"]
