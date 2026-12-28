"""The thirty-first review: set up from scratch in Docker, the way a new user would, following the README."""
import asyncio
import json
import shutil
import socket
import time
from pathlib import Path

import yaml
from aiohttp.test_utils import TestClient, TestServer

from caltopo_tak_bridge import tak
from caltopo_tak_bridge.bridge import Bridge
from caltopo_tak_bridge.config import load_config, validate
from caltopo_tak_setup import auth
from caltopo_tak_setup import web as w

ROOT = Path(__file__).resolve().parent.parent


def test_a_new_install_lists_the_tak_server_address_as_still_to_do(tmp_path):
    """The example settings had a made-up TAK Server address (tak.example.org) filled in. The TAK screen
    showed it as if it were set, and the Status screen's list of what is still missing left it out, so a
    new user who loaded the certificates got a bridge trying to reach a server that doesn't exist."""
    shutil.copy(ROOT / "config.example.yaml", tmp_path / "config.yaml")
    (tmp_path / "certs").mkdir()
    for f in ("tak-ca.pem", "caltopo.pem", "caltopo.key"):
        (tmp_path / "certs" / f).write_text("x", encoding="utf-8")
    assert validate(load_config(tmp_path / "config.yaml", check=False)) == ["tak.host is empty"]


def test_the_tak_test_with_no_address_says_so_and_connects_nowhere(monkeypatch):
    """Windows takes an empty name to mean the computer itself, so the Test button would have tried there."""
    async def nowhere(*a, **k):
        raise AssertionError("tried to connect")
    monkeypatch.setattr(asyncio, "open_connection", nowhere)
    problem = asyncio.run(tak.probe({"host": "", "port": 8089, "ca_file": ""}, {"cert_file": "", "key_file": ""}))
    assert "no TAK Server address yet" in problem


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_restart_resets_started_on_the_status_screen(tmp_path):
    """After pressing Restart (or Start), the Status screen still said "Started 3 minutes ago", counting from
    when the program began, so it looked as if Restart had done nothing."""
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({
        "caltopo": {"url": "http://127.0.0.1:9"},
        "tak": {"host": "127.0.0.1", "port": _free_port(), "ca_file": "",
                "channels": {"main": {"cert_file": "c.pem", "key_file": "c.key"}}},
        "maps": [], "logging": {"level": "INFO", "file": ""}}), encoding="utf-8")

    async def go():
        b = Bridge(load_config(tmp_path / "config.yaml", check=False))
        task = asyncio.create_task(b.run())
        try:
            await asyncio.sleep(1)
            b.started = time.time() - 600          # as if it had been running for ten minutes
            (tmp_path / "bridge.restart").write_text("restart", encoding="utf-8")
            for _ in range(40):
                await asyncio.sleep(0.25)
                if not (tmp_path / "bridge.restart").exists() and time.time() - b.started < 60:
                    break
            return time.time() - b.started
        finally:
            b.stopped.set()
            await asyncio.wait_for(task, 10)
    assert asyncio.run(go()) < 60


def _page(tmp_path, maps=()):
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({
        "tak": {"host": "x", "channels": {"main": {}}}, "maps": list(maps),
        "to_caltopo": {"enabled": True, "connect_key": "KEY1"}}), encoding="utf-8")
    page = w.Page(tmp_path / "config.yaml")
    page.save_settings(password_hash=auth.hash_password("correct horse 1"))
    return page


def _running(tmp_path):
    (tmp_path / "status.json").write_text(json.dumps({
        "time": time.time(), "started": time.time(), "paused": False,
        "caltopo": {"url": "https://caltopo.com", "signed": False},
        "tak": {"main": {"connected": True, "sent": 0}}, "maps": [], "to_caltopo": None,
        "from_tak": {"stats": {"added": 0, "updated": 0, "deleted": 0, "failed": 0}, "errors": {}}}), encoding="utf-8")


async def _get(page, path):
    async with TestClient(TestServer(w.make_app(page))) as c:
        s = c.server.app[w.SESSIONS]
        c.session.cookie_jar.update_cookies({w.COOKIE: s.start("t", auth.password_tag(page.settings()["password_hash"]))})
        return await (await c.get(path)).text()


def test_status_doesnt_ask_for_a_caltopo_account_nobody_needs(tmp_path):
    """With no map set to take TAK drawings, Status still said "Your CalTopo account isn't connected yet",
    which reads as a step left undone. The account is only needed for sending TAK drawings to CalTopo."""
    page = _page(tmp_path, [{"id": "MAP01", "title": "Search"}])
    _running(tmp_path)
    off = asyncio.run(_get(page, "/status"))
    assert "TAK items to CalTopo" in off and "isn't connected yet" not in off and "Off." in off
    page = _page(tmp_path, [{"id": "MAP01", "title": "Search", "send_tak_items": True}])
    wanted = asyncio.run(_get(page, "/status"))
    assert "Your CalTopo account isn't connected yet" in wanted


def test_to_caltopo_doesnt_call_a_waiting_bridge_not_running(tmp_path):
    """Status said "The bridge is running, but waiting for its settings" while the To CalTopo screen said
    "The bridge isn't running"."""
    page = _page(tmp_path)
    (tmp_path / "status.json").write_text(json.dumps({"time": time.time(), "waiting": "tak.host is empty"}),
                                          encoding="utf-8")
    text = asyncio.run(_get(page, "/to-caltopo"))
    assert text.count("still waiting for its settings") == 2
