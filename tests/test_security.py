"""The ninth review: things an attacker could try against the setup page, and what a faulty or
hostile TAK client or CalTopo map could make the bridge do."""
import asyncio
import os
import sys
import time

import yaml
from aiohttp.test_utils import TestClient, TestServer

from caltopo_tak_bridge import cot, fromtak, positions
from caltopo_tak_bridge.config import DEFAULTS, map_settings, merge, validate
from caltopo_tak_setup import auth
from caltopo_tak_setup import web as w

from .test_fromtak import marker


def _page(tmp_path, pw=True):
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {"host": "x", "channels": {"main": {}}}}), encoding="utf-8")
    page = w.Page(tmp_path / "config.yaml")
    if pw:
        page.save_settings(password_hash=auth.hash_password("correct horse 1"))
    return page


def test_the_page_tells_the_browser_to_run_no_scripts(tmp_path):
    async def go():
        async with TestClient(TestServer(w.make_app(_page(tmp_path)))) as c:
            r = await c.get("/login")
            return r.headers["Content-Security-Policy"]
    csp = asyncio.run(go())
    assert "default-src 'none'" in csp and "script-src" not in csp and "form-action 'self'" in csp


def test_first_password_only_from_this_computer_by_its_own_name(tmp_path):
    """A web site that points its own name at this computer (DNS rebinding) must not be able to choose
    the page password, even though its requests come from this computer."""
    page = _page(tmp_path, pw=False)

    async def go():
        async with TestClient(TestServer(w.make_app(page))) as c:
            port = c.server.port
            r = await c.post("/first", data={"pw": "attacker pw 123", "again": "attacker pw 123"},
                             headers={"Host": f"evil.example:{port}", "Origin": f"http://evil.example:{port}"},
                             allow_redirects=False)
            return r.status, await r.text()
    status, text = asyncio.run(go())
    assert "can only be chosen on" in text and "set-password" in text
    assert not page.settings().get("password_hash")


def test_page_password_file_is_private(tmp_path):
    page = _page(tmp_path)
    if sys.platform != "win32":
        assert os.stat(page.settings_file).st_mode & 0o077 == 0


def test_changing_the_password_ends_every_sign_in_and_sign_ins_expire():
    clock = [1000.0]
    s = auth.Sessions(clock=lambda: clock[0])
    old = auth.password_tag("hash-1")
    tok = s.start("1.2.3.4", old)
    assert s.get(tok, old)
    assert s.get(tok, auth.password_tag("hash-2")) is None          # password changed: signed out
    tok = s.start("1.2.3.4", old)
    for _ in range(12 * 6 + 1):                                     # a screen that refreshes every 10 minutes
        clock[0] += 600
        if not s.get(tok, old):
            break
    assert clock[0] - 1000 <= auth.MAX_SESSION_SECONDS + 600        # ended after 12 hours at most


def test_wrong_passwords_are_counted_per_ipv6_block():
    assert auth.client_key("2001:db8:1:2::5") == auth.client_key("2001:db8:1:2:ffff::9") == "2001:db8:1:2::/64"
    assert auth.client_key("2001:db8:1:3::5") != auth.client_key("2001:db8:1:2::5")
    assert auth.client_key("::ffff:10.0.0.7") == "10.0.0.7"
    assert auth.client_key("10.0.0.7") == "10.0.0.7"


def test_a_strange_map_id_from_caltopo_never_reaches_the_page(tmp_path):
    page = _page(tmp_path)
    page.update_local("caltopo", {"team_id": "TEAM1"})      # the list is only read with an account connected
    page.map_list = (time.time(), [{"id": '"><b>x</b>', "title": "Bad", "folder": ""},
                                   {"id": "GOOD1", "title": "Good", "folder": ""}], "")

    async def go():
        async with TestClient(TestServer(w.make_app(page))) as c:
            s = c.server.app[w.SESSIONS]
            c.session.cookie_jar.update_cookies({w.COOKIE: s.start("t", auth.password_tag(page.settings()["password_hash"]))})
            r = await c.get("/maps", allow_redirects=False)
            return r.status, await r.text()
    status, text = asyncio.run(go())
    assert status == 200
    assert "GOOD1" in text and "<b>x</b>" not in text and "Bad" not in text


def test_settings_refuse_a_map_id_that_isnt_one(tmp_path):
    cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}}, "maps": [{"id": "../acct/1"}]})
    assert any("letters and digits only" in p for p in validate(cfg))


def test_document_type_tricks_are_refused():
    laughs = ('<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;">]>'
              '<event uid="x" type="a-f-G"><detail>&lol2;</detail></event>')
    assert cot.parse(laughs) is None
    assert cot.parse('<event uid="x" type="a-f-G"><detail><!ENTITY x SYSTEM "file:///etc/passwd"></detail></event>') is None
    assert cot.parse('<event uid="x" type="a-f-G"><detail/></event>') is not None


def pli(uid="U1", callsign="ALPHA-1", lat=36.1627, lon=-86.7816):
    return (f'<event version="2.0" uid="{uid}" type="a-f-G-U-C" time="t" start="t" stale="t" how="m-g">'
            f'<point lat="{lat}" lon="{lon}" hae="0" ce="9" le="9"/><detail><contact callsign="{callsign}"/>'
            '<__group name="Cyan" role="Team Member"/><takv platform="ATAK"/></detail></event>')


def test_positions_refuse_bad_numbers_and_clean_names():
    assert positions.parse_pli(pli(lat="nan")) is None
    assert positions.parse_pli(pli(lat=95)) is None
    assert positions.parse_pli(pli(lon=-181)) is None
    p = positions.parse_pli(pli(callsign="EVIL&#10;2026-12-09 ERROR fake log line"))
    assert p and "\n" not in p.callsign
    assert len(positions.parse_pli(pli(callsign="A" * 500)).callsign) == 80


def test_a_flood_of_made_up_tak_users_is_capped(monkeypatch):
    monkeypatch.setattr(positions, "MAX_USERS", 50)
    cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}},
                           "to_caltopo": {"enabled": True, "connect_key": "TAKTEST1"}})
    s = positions.PositionSender(cfg)
    for i in range(500):
        s.on_cot("main", pli(uid=f"FAKE-{i}", callsign=f"FAKE{i}"))
    assert len(s.users) == 50


def test_tak_items_are_kept_to_a_sensible_size(tmp_path, monkeypatch):
    big = marker(name="T" * 5000).replace("meet here", "R" * 50000)
    item = fromtak.parse(big)
    assert len(item.properties["title"]) == fromtak.MAX_TITLE
    assert len(item.properties["description"]) < fromtak.MAX_DESCRIPTION + 100
    pts = "".join(f'<link point="36.{i:05d},-86.5"/>' for i in range(fromtak.MAX_POINTS + 1))
    huge = (f'<event version="2.0" uid="D-9" type="u-d-f" time="t" start="t" stale="t" how="h-e">'
            f'<point lat="36" lon="-86.5" hae="0" ce="9" le="9"/><detail><contact callsign="x"/>{pts}'
            '<creator uid="ANDROID-1" callsign="ALPHA-1"/></detail></event>')
    assert fromtak.parse(huge) is None

    monkeypatch.setattr(fromtak, "MAX_WAITING", 20)
    cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}}})
    cfg["maps"] = [{"id": "MAP01", "title": "T", "send_tak_items": True}]
    ft = fromtak.FromTak(cfg, tmp_path)
    ft.maps = [map_settings(cfg, m) for m in cfg["maps"]]
    for i in range(300):
        ft.on_cot("main", marker(uid=f"SPAM-{i}"))
    assert len(ft.pending) == 20 and ft.overflow == 280


def test_items_from_tak_are_written_a_few_at_a_time(tmp_path):
    class Client:
        signed = True
        writes = 0

        async def request(self, method, path, body=None):
            Client.writes += 1
            return {"id": f"F{Client.writes}"}

        async def since(self, *a, **k):
            return {"state": {"features": [{"id": "FOLDER", "properties": {"class": "Folder", "title": "From TAK"}}]}}

    async def go():
        cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}}})
        cfg["maps"] = [{"id": "MAP01", "title": "T", "send_tak_items": True}]
        ft = fromtak.FromTak(cfg, tmp_path)
        ft.maps = [map_settings(cfg, m) for m in cfg["maps"]]
        ft.client = Client()
        for i in range(50):
            ft.on_cot("main", marker(uid=f"M-{i}"))
        ft.start()
        await asyncio.sleep(2.5)
        await ft.stop()
        return ft
    ft = asyncio.run(go())
    assert Client.writes == fromtak.MAX_PER_ROUND and len(ft.pending) == 50 - fromtak.MAX_PER_ROUND


def test_docker_setup_is_locked_down():
    from pathlib import Path
    d = yaml.safe_load((Path(__file__).resolve().parent.parent / "docker-compose.yml").read_text(encoding="utf-8"))
    for name, svc in d["services"].items():
        assert svc.get("read_only") is True, name
        assert "ALL" in (svc.get("cap_drop") or []), name
        assert "no-new-privileges:true" in (svc.get("security_opt") or []), name
        assert svc["logging"]["options"]["max-size"], name          # Docker's log can't fill the disk
        for port in svc.get("ports") or []:                          # Docker opens ports past the firewall
            assert str(port).startswith("127.0.0.1:"), (name, port)

