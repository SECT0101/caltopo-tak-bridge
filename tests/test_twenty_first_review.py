"""The twenty-first review: the README and screens checked against the code, and the code that sends TAK
drawings and TAK users' positions to CalTopo read again. A Windows command in the README that pointed at the
wrong settings file, "team" wording for a personal account, circles and arrows not said to be left out, and
the same log line every 2 seconds when no CalTopo account is connected."""
import asyncio
import json
import logging
import time
import types

import yaml
from aiohttp.test_utils import TestClient, TestServer

from caltopo_tak_bridge import fromtak
from caltopo_tak_bridge.config import DEFAULTS, map_settings, merge
from caltopo_tak_setup import auth
from caltopo_tak_setup import web as w

from .test_fromtak import marker
from .test_outages import ROOT


def test_no_credential_is_logged_once_not_every_two_seconds(tmp_path, monkeypatch, caplog):
    """Before: with "Markers, lines and areas that TAK users draw" ticked and no CalTopo account connected, every
    round that had TAK items in it (every 2 seconds) logged the same warning."""
    cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}}})
    cfg["maps"] = [{"id": "MAP01", "title": "T", "send_tak_items": True}]
    ft = fromtak.FromTak(cfg, tmp_path)
    ft.maps = [map_settings(cfg, m) for m in cfg["maps"]]
    ft.client = types.SimpleNamespace(signed=False)
    rounds = []
    real_sleep = asyncio.sleep

    async def fast(_seconds):
        rounds.append(1)
        if len(rounds) > 6:
            raise asyncio.CancelledError
        ft.on_cot("main", marker(uid=f"M-{len(rounds)}"))     # TAK keeps sending items
        await real_sleep(0)
    monkeypatch.setattr(fromtak, "asyncio", types.SimpleNamespace(sleep=fast, CancelledError=asyncio.CancelledError))
    caplog.set_level(logging.WARNING)
    try:
        asyncio.run(ft.run())
    except asyncio.CancelledError:
        pass
    said = [r for r in caplog.records if "no CalTopo credential" in r.getMessage()]
    assert len(rounds) > 6 and len(said) == 1


def test_the_readme_windows_command_points_at_the_real_settings():
    """Before: the README's command to keep the page to one computer used -c config.yaml. On Windows the settings
    are in C:\\ProgramData\\CaltopoTakBridge, so it made a second settings file and changed nothing."""
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "set-password --listen 127.0.0.1 -c config.yaml" not in text
    assert "set-password --listen 127.0.0.1 -c C:\\ProgramData\\CaltopoTakBridge\\config.yaml" in text


def test_circles_and_arrows_are_left_out_and_the_readme_says_so():
    circle = ('<event version="2.0" uid="C-1" type="u-d-c-c" time="t" start="t" stale="t" how="h-e">'
              '<point lat="36.0" lon="-86.5" hae="0" ce="9" le="9"/><detail><contact callsign="Circle"/>'
              '<creator uid="ANDROID-1" callsign="ALPHA-1" time="t" type="a-f-G-U-C"/></detail></event>')
    assert fromtak.parse(circle) is None
    assert "Circles, ellipses, arrows, routes, and range and bearing lines drawn in TAK aren't sent" in (ROOT / "README.md").read_text(encoding="utf-8")


def test_the_maps_screen_says_your_list_not_the_teams(tmp_path):
    """Before: with your own account connected, the Maps screen spoke of "the team's list"."""
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"caltopo": {"team_id": "ACCT1"},
                                                          "tak": {"host": "x", "channels": {"main": {}}},
                                                          "maps": [{"id": "ABC123", "title": "Search"}]}), encoding="utf-8")
    (tmp_path / "setup-page.json").write_text(json.dumps({"password_hash": auth.hash_password("correct horse 1")}))
    page = w.Page(tmp_path / "config.yaml")
    page.map_list = (time.time(), [], "")
    tag = auth.password_tag(page.settings()["password_hash"])

    async def go():
        async with TestClient(TestServer(w.make_app(page))) as c:
            s = c.server.app[w.SESSIONS]
            c.session.cookie_jar.update_cookies({w.COOKIE: s.start("t", tag)})
            return await (await c.get("/maps")).text()
    html = asyncio.run(go())
    assert "not in your list of maps" in html and "team's" not in html
