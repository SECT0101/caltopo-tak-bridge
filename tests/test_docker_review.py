"""The tenth review: running in Docker (on infra-TAK or any server), behind a reverse proxy, and settings
typed by hand."""
import asyncio
import json
import time

import pytest
import yaml
from aiohttp.test_utils import TestClient, TestServer

from caltopo_tak_bridge import __version__, fromtak
from caltopo_tak_bridge.__main__ import health
from caltopo_tak_bridge.config import DEFAULTS, ConfigError, load_config, map_settings, merge
from caltopo_tak_setup import auth
from caltopo_tak_setup import web as w

from .test_fromtak import marker


def _page(tmp_path, proxies=""):
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {"host": "x", "channels": {"main": {}}}}), encoding="utf-8")
    page = w.Page(tmp_path / "config.yaml", proxies=proxies)
    page.save_settings(password_hash=auth.hash_password("correct horse 1"))
    return page


@pytest.mark.parametrize("change, words", [
    ({"caltopo": {"update_seconds": "ten"}}, "caltopo.update_seconds should be a number"),
    ({"maps": {"ABC": 1}}, "maps should be a list"),
    ({"tak": {"port": "eighty"}}, "tak.port should be a number"),
    ({"tak": {"channels": [{"main": {}}]}}, "tak.channels should hold one section per connection"),
    ({"caltopo": 5}, "caltopo: should be a section"),
    ({"defaults": {"trail_minutes": "lots"}}, "defaults: trail_minutes should be a number"),
    ({"maps": [{"id": "ABC1", "folders_only": "Ops"}]}, "folders_only should be a list"),
    ({"backoff": {"steps_seconds": 5}}, "backoff.steps_seconds should be a list"),
])
def test_a_mistake_typed_into_the_settings_is_said_in_words(tmp_path, change, words):
    """Before, these stopped the bridge (and the setup page) with a Python error, and Docker restarted it
    over and over. Now the bridge waits and the page says what to fix."""
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(change), encoding="utf-8")
    with pytest.raises(ConfigError) as e:
        load_config(tmp_path / "config.yaml", check=False)
    assert words in str(e.value)


def test_a_number_typed_in_quotes_still_works(tmp_path):
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {"port": "8089"}, "caltopo": {"update_seconds": "5"}}),
                                          encoding="utf-8")
    cfg = load_config(tmp_path / "config.yaml", check=False)
    assert cfg["tak"]["port"] == 8089 and cfg["caltopo"]["update_seconds"] == 5


def test_behind_a_trusted_proxy_wrong_passwords_count_per_visitor(tmp_path):
    """Behind Caddy every visitor arrives from the proxy's address. Without this, five wrong passwords from
    anyone on the internet would lock everyone out, over and over."""
    page = _page(tmp_path, proxies="127.0.0.0/8")

    async def go():
        async with TestClient(TestServer(w.make_app(page))) as c:
            for _ in range(auth.FAILS_ALLOWED):
                await c.post("/login", data={"pw": "wrong"}, headers={"X-Forwarded-For": "203.0.113.9"})
            r = await c.post("/login", data={"pw": "correct horse 1"}, headers={"X-Forwarded-For": "203.0.113.9"},
                             allow_redirects=False)
            locked = r.status == 200 and "Too many tries" in await r.text()
            r = await c.post("/login", data={"pw": "correct horse 1"}, headers={"X-Forwarded-For": "198.51.100.7"},
                             allow_redirects=False)
            return locked, r.status
    locked, other = asyncio.run(go())
    assert locked and other == 302


def test_forwarded_for_is_ignored_unless_the_proxy_is_trusted(tmp_path):
    """Otherwise anyone could make up a new address for every guess and never be locked out."""
    page = _page(tmp_path)          # no trusted proxies

    async def go():
        async with TestClient(TestServer(w.make_app(page))) as c:
            for i in range(auth.FAILS_ALLOWED):
                await c.post("/login", data={"pw": "wrong"}, headers={"X-Forwarded-For": f"203.0.113.{i}"})
            r = await c.post("/login", data={"pw": "correct horse 1"}, headers={"X-Forwarded-For": "198.51.100.7"})
            return await r.text()
    assert "Too many tries" in asyncio.run(go())


def test_client_address_takes_the_address_the_proxy_saw():
    from types import SimpleNamespace

    class Req(dict):
        def __init__(self, remote, xff):
            super().__init__()
            self.remote = remote
            self.headers = SimpleNamespace(getall=lambda name, default=None: [xff] if xff else [])
            self.app = {w.PAGE: SimpleNamespace(proxies=w.trusted_proxies("172.16.0.0/12"))}
    # The visitor can put anything in front; only what the trusted proxy added last counts.
    assert w.client_address(Req("172.18.0.1", "6.6.6.6, 203.0.113.5")) == "203.0.113.5"
    assert w.client_address(Req("172.18.0.1", "")) == "172.18.0.1"
    assert w.client_address(Req("203.0.113.5", "1.2.3.4")) == "203.0.113.5"       # not through the proxy
    assert w.client_address(Req("172.18.0.1", "not an address")) == "172.18.0.1"


def test_nobody_signed_out_can_send_a_big_body(tmp_path):
    async def go():
        async with TestClient(TestServer(w.make_app(_page(tmp_path)))) as c:
            r = await c.post("/login", data={"pw": "x" * (w.MAX_BODY_SIGNED_OUT + 10)})
            return r.status
    assert asyncio.run(go()) == 413


def test_health_check_needs_no_sign_in_and_says_nothing_else(tmp_path):
    async def go():
        async with TestClient(TestServer(w.make_app(_page(tmp_path)))) as c:
            r = await c.get("/health", allow_redirects=False)
            return r.status, await r.json(), r.headers.get("Content-Security-Policy")
    status, body, csp = asyncio.run(go())
    assert status == 200 and body == {"status": "ok", "version": __version__} and csp


def test_bridge_health_command_reads_the_status_file(tmp_path):
    (tmp_path / "config.yaml").write_text("site: x\n", encoding="utf-8")
    assert health(str(tmp_path / "config.yaml")) == 1                    # no status yet
    (tmp_path / "status.json").write_text(json.dumps({"time": time.time()}), encoding="utf-8")
    assert health(str(tmp_path / "config.yaml")) == 0
    (tmp_path / "status.json").write_text(json.dumps({"time": time.time() - 300}), encoding="utf-8")
    assert health(str(tmp_path / "config.yaml")) == 1


def test_sign_in_memory_is_tidied():
    clock = [1000.0]
    s = auth.Sessions(clock=lambda: clock[0])
    for i in range(auth.MAX_KEPT + 50):
        s.failed(f"10.0.{i // 250}.{i % 250}")
    clock[0] += auth.LOCK_SECONDS + 1
    s.failed("192.0.2.1")
    assert len(s.fails) <= auth.MAX_KEPT


def test_a_delete_from_another_tak_group_is_ignored(tmp_path):
    cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}, "other": {}}}})
    cfg["maps"] = [{"id": "MAP01", "title": "T", "send_tak_items": True}]
    ft = fromtak.FromTak(cfg, tmp_path)
    ft.maps = [map_settings(cfg, m) for m in cfg["maps"]]
    ft.items = {"M-1": {"MAP01": {"id": "F1", "cls": "Marker", "fp": "x"}}}
    gone = marker(uid="X").replace('type="b-m-p-s-m"', 'type="t-x-d-d"').replace(
        "<detail>", '<detail><link uid="M-1" relation="none" type="none"/>', 1)
    ft.on_cot("other", gone)
    assert not ft.pending
    ft.on_cot("main", gone)
    assert ft.pending == {"M-1": ("main", None)}


def test_status_screen_says_what_the_bridge_waits_for_and_why_it_stopped(tmp_path):
    page = _page(tmp_path)
    status = tmp_path / "status.json"

    async def go():
        async with TestClient(TestServer(w.make_app(page))) as c:
            s = c.server.app[w.SESSIONS]
            c.session.cookie_jar.update_cookies({w.COOKIE: s.start("t", auth.password_tag(page.settings()["password_hash"]))})
            status.write_text(json.dumps({"time": time.time(), "waiting": "tak.host is empty"}), encoding="utf-8")
            waiting = await (await c.get("/status")).text()
            status.write_text(json.dumps({"time": time.time(), "paused": True, "paused_why": "CalTopo refused <it>"}),
                              encoding="utf-8")
            stopped = await (await c.get("/status")).text()
            users = (await c.get("/to-caltopo")).status
            return waiting, stopped, users
    waiting, stopped, users = asyncio.run(go())
    assert "Waiting for its settings" in waiting and "tak.host is empty" in waiting
    assert "CalTopo refused &lt;it&gt;" in stopped and "Start the bridge" in stopped
    assert users == 200


def test_a_password_hash_from_the_environment_wins_and_is_never_saved(tmp_path, monkeypatch):
    page = _page(tmp_path)
    env_hash = auth.hash_password("from the installer 1")
    monkeypatch.setenv("SETUP_PASSWORD_HASH", env_hash)
    assert page.settings()["password_hash"] == env_hash
    page.save_settings(listen="127.0.0.1")
    assert json.loads(page.settings_file.read_text())["password_hash"] != env_hash
    monkeypatch.setenv("SETUP_PASSWORD_HASH", "not a hash")
    assert page.settings()["password_hash"] != "not a hash"
