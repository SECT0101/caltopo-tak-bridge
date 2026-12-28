"""The thirty-eighth review: pip run as Administrator reading a config file any user can make, the sign-in
lock-out dodged with a made-up X-Forwarded-For, a map or TAK client big enough to fill the memory, settings
changed when their credential couldn't be saved, and smaller fixes found on the way."""
import asyncio
import json
import time
from pathlib import Path

import pytest
import yaml
from aiohttp import FormData
from aiohttp.test_utils import TestClient, TestServer

from caltopo_tak_bridge import fromtak, tak
from caltopo_tak_bridge.caltopo import MAX_ANSWER_BYTES, CalTopoError, read_text
from caltopo_tak_bridge.config import DEFAULTS, load_config, map_settings, merge
from caltopo_tak_setup import auth
from caltopo_tak_setup import web as w
from caltopo_tak_setup.web import Page, make_app

from .test_fromtak import marker

ROOT = Path(__file__).resolve().parents[1]
PS1 = ROOT / "deploy" / "windows" / "CaltopoBridge.ps1"


# --- the Windows script ---------------------------------------------------------------------------------

def test_pip_takes_no_settings_from_files_any_user_can_make():
    """-I doesn't stop pip reading C:\\ProgramData\\pip\\pip.ini, and any user can make that folder. pip run as
    Administrator could then put the libraries elsewhere (the update silently not applied) or write its log
    anywhere. pip skips every config file when PIP_CONFIG_FILE is the null device."""
    text = PS1.read_text(encoding="utf-8")
    code = [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
    set_at = next(i for i, ln in enumerate(code) if ln.strip() == "$env:PIP_CONFIG_FILE = 'nul'")
    cleared = next(i for i, ln in enumerate(code) if "PIP_*" in ln and "Remove-Item" in ln)
    first_pip = next(i for i, ln in enumerate(code) if "-m pip" in ln or "-m venv" in ln)
    assert cleared < set_at < first_pip


# --- signing in -------------------------------------------------------------------------------------------

def _page(tmp_path, proxies=""):
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {"host": "x", "channels": {"main": {}}}}), encoding="utf-8")
    (tmp_path / "setup-page.json").write_text(json.dumps({"password_hash": auth.hash_password("correct horse 1")}))
    return Page(tmp_path / "config.yaml", proxies=proxies)


def test_a_made_up_forwarded_address_doesnt_get_round_the_lock_out(tmp_path, monkeypatch):
    """Behind a trusted proxy each try could name a new X-Forwarded-For address and never be locked out.
    Passwords are checked one at a time for the whole page now, with a pause after each wrong one, and away
    from the page's own loop."""
    monkeypatch.setattr(auth, "WRONG_PASSWORD_PAUSE", 0.3)
    page = _page(tmp_path, proxies="127.0.0.1/32,::1/128")

    async def go():
        async with TestClient(TestServer(make_app(page))) as c:
            origin = {"Origin": f"http://{c.server.host}:{c.server.port}"}

            async def wrong(i):
                return await c.post("/login", data={"pw": f"guess {i}"}, allow_redirects=False,
                                    headers={**origin, "X-Forwarded-For": f"203.0.113.{i}"})
            started = time.monotonic()
            answers = await asyncio.gather(*(wrong(i) for i in range(4)))
            took = time.monotonic() - started
            assert all(r.status == 200 for r in answers)
            assert took >= 4 * 0.3 - 0.05, took          # one after another, not side by side
            # The page answers other requests while a password is checked.
            started = time.monotonic()
            r = await c.get("/health")
            assert r.status == 200 and time.monotonic() - started < 0.3
            # A right password still signs in, and clears the try counted against that address.
            r = await c.post("/login", data={"pw": "correct horse 1"}, allow_redirects=False,
                             headers={**origin, "X-Forwarded-For": "203.0.113.50"})
            assert r.status == 302 and r.headers["Location"] == "/status"
            assert auth.client_key("203.0.113.50") not in c.server.app[w.SESSIONS].fails
    asyncio.run(go())


def test_too_many_waiting_sign_ins_are_turned_away(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "WRONG_PASSWORD_PAUSE", 0.5)
    monkeypatch.setattr(auth, "MAX_WAITING_SIGN_INS", 2)
    page = _page(tmp_path, proxies="127.0.0.1/32,::1/128")

    async def go():
        async with TestClient(TestServer(make_app(page))) as c:
            origin = {"Origin": f"http://{c.server.host}:{c.server.port}"}

            async def wrong(i):
                r = await c.post("/login", data={"pw": "nope"}, allow_redirects=False,
                                 headers={**origin, "X-Forwarded-For": f"198.51.100.{i}"})
                return await r.text()
            pages = await asyncio.gather(*(wrong(i) for i in range(4)))
            assert sum("Too many people" in p for p in pages) >= 1
            assert page.sign_ins_waiting == 0
    asyncio.run(go())


def test_many_tries_at_once_from_one_address_get_one_check(tmp_path, monkeypatch):
    """Tries sent together from one address can't all slip past the lock-out check: one waits its turn, the
    rest are turned away unchecked. (Later review: one waiting try per address, so one address can't fill the
    line.)"""
    monkeypatch.setattr(auth, "WRONG_PASSWORD_PAUSE", 0.2)
    page = _page(tmp_path)

    async def go():
        async with TestClient(TestServer(make_app(page))) as c:
            origin = {"Origin": f"http://{c.server.host}:{c.server.port}"}
            answers = await asyncio.gather(*(c.post("/login", data={"pw": "nope"}, headers=origin,
                                                    allow_redirects=False) for _ in range(auth.FAILS_ALLOWED + 3)))
            texts = [await r.text() for r in answers]
            assert sum("That password isn" in t for t in texts) == 1
            assert sum("Too many people" in t for t in texts) == auth.FAILS_ALLOWED + 2
            for _ in range(auth.FAILS_ALLOWED - 1):
                await c.post("/login", data={"pw": "nope"}, headers=origin, allow_redirects=False)
            r = await c.post("/login", data={"pw": "correct horse 1"}, headers=origin, allow_redirects=False)
            assert r.status == 200 and "Too many tries" in await r.text()
    asyncio.run(go())


# --- the page's own settings --------------------------------------------------------------------------------

def _locked(monkeypatch, name):
    real = Path.read_text

    def read_text(self, *a, **k):
        if self.name == name:
            raise PermissionError(13, "The process cannot access the file because it is being used by another process")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "read_text", read_text)


def test_a_password_hash_from_docker_still_signs_in_when_the_file_cant_be_read(tmp_path, monkeypatch):
    page = _page(tmp_path)
    monkeypatch.setenv("SETUP_PASSWORD_HASH", auth.hash_password("from docker 123"))
    _locked(monkeypatch, "setup-page.json")

    async def go():
        async with TestClient(TestServer(make_app(page))) as c:
            origin = {"Origin": f"http://{c.server.host}:{c.server.port}"}
            r = await c.post("/login", data={"pw": "from docker 123"}, headers=origin, allow_redirects=False)
            assert r.status == 302 and r.headers["Location"] == "/status"
    asyncio.run(go())


def _signed_in(c, page):
    tag = auth.password_tag(page.settings().get("password_hash", ""))
    s = c.server.app[w.SESSIONS]
    tok = s.start("t", tag)
    c.session.cookie_jar.update_cookies({w.COOKIE: tok})
    return s.get(tok, tag)["csrf"], {"Origin": f"http://{c.server.host}:{c.server.port}"}


def test_settings_stay_as_they_were_when_the_credential_cant_be_saved(tmp_path, monkeypatch):
    """The account ID was saved before the credential: with secrets.json busy, the bridge paired the new ID
    with the old credential, while the page said nothing was saved."""
    from caltopo_tak_bridge.secrets import SecretsUnreadable
    page = _page(tmp_path)

    def busy(values):
        raise SecretsUnreadable("secrets.json can't be read just now, so nothing was saved or forgotten")
    monkeypatch.setattr(page.store, "set", busy)

    async def go():
        async with TestClient(TestServer(make_app(page))) as c:
            csrf, origin = _signed_in(c, page)
            r = await c.post("/caltopo", data={"csrf": csrf, "url": "https://caltopo.com", "team_id": "NEWTEAM",
                                               "cred_id": "ID", "cred_secret": "c2VjcmV0", "update_seconds": "30"},
                             headers=origin, allow_redirects=False)
            assert r.status == 302
    asyncio.run(go())
    assert page.local().get("caltopo", {}).get("team_id") != "NEWTEAM"


def test_a_file_sent_in_place_of_a_text_box_isnt_an_error(tmp_path):
    page = _page(tmp_path)

    async def go():
        async with TestClient(TestServer(make_app(page))) as c:
            csrf, origin = _signed_in(c, page)
            for path, field in (("/caltopo", "url"), ("/tak", "host"), ("/to-caltopo", "connect_key"),
                                ("/maps", "add_id"), ("/caltopo/connect", "activation"), ("/tak/channel", "name"),
                                ("/tak/channel/remove", "name")):
                form = FormData()
                form.add_field("csrf", csrf)
                form.add_field(field, b"x", filename="x.txt", content_type="text/plain")
                r = await c.post(path, data=form, headers=origin, allow_redirects=False)
                assert r.status in (200, 302), (path, r.status)
    asyncio.run(go())


# --- sizes ----------------------------------------------------------------------------------------------

def test_a_map_too_big_for_the_bridge_says_what_to_do():
    """A map editor could make the answer 100 MB, and the bridge held several copies of it while reading it:
    about 900 MB, past Docker's 1 GB limit once the old copy was counted."""
    assert MAX_ANSWER_BYTES <= 48 * 1024 * 1024

    class Answer:
        content_length = MAX_ANSWER_BYTES + 1
        charset = "utf-8"
    with pytest.raises(CalTopoError, match="too big for the bridge.*split it"):
        asyncio.run(read_text(Answer()))


def test_the_tak_send_queue_is_limited_by_size(monkeypatch):
    monkeypatch.setattr(tak, "MAX_QUEUED", 1000)
    cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}}})

    async def go():
        t = tak.TakConnection("main", cfg, lambda *a: None)
        for _ in range(5):
            t.send("x" * 300)
        return t.queue.qsize(), t.queued, t.dropped
    assert asyncio.run(go()) == (3, 900, 2)


def _drawing(uid, n, parent):
    links = "".join(f'<link point="{36 + i / 1000},{-86.5 + (i % 7) / 1000}"/>' for i in range(n))
    return (f'<event version="2.0" uid="{uid}" type="u-d-f" time="t" start="t" stale="t" how="h-e">'
            f'<point lat="36.0" lon="-86.5" hae="0" ce="9" le="9"/><detail><contact callsign="Line"/>{links}'
            f'{parent}</detail></event>')


def _from_tak(tmp_path):
    cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}}})
    cfg["maps"] = [{"id": "MAP01", "title": "T", "send_tak_items": True}]
    ft = fromtak.FromTak(cfg, tmp_path)
    ft.maps = [map_settings(cfg, m) for m in cfg["maps"]]
    return ft


def _parent(callsign, uid):
    return f'<link uid="{uid}" production_time="t" type="a-f-G-U-C" parent_callsign="{callsign}" relation="p-p"/>'


def test_items_waiting_for_caltopo_are_limited_by_points_and_by_sender(tmp_path, monkeypatch):
    """1000 waiting items of 5000 points each came to about 800 MB, and one TAK user could fill the queue."""
    monkeypatch.setattr(fromtak, "MAX_WAITING_POINTS", 25)
    ft = _from_tak(tmp_path)
    a = _parent("ALPHA-1", "ANDROID-1")
    for i in range(3):
        ft.on_cot("main", _drawing(f"D-{i}", 10, a))
    assert sorted(ft.pending) == ["D-0", "D-1"] and ft.overflow == 1

    monkeypatch.setattr(fromtak, "MAX_WAITING_POINTS", 10_000)
    monkeypatch.setattr(fromtak, "MAX_WAITING_PER_SENDER", 2)
    ft = _from_tak(tmp_path)
    for i in range(3):
        ft.on_cot("main", marker(uid=f"A-{i}", parent=a))
    ft.on_cot("main", marker(uid="B-0", parent=_parent("BRAVO-1", "ANDROID-2")))
    assert sorted(ft.pending) == ["A-0", "A-1", "B-0"]
    ft.on_cot("main", marker(uid="A-0", lat=36.2, parent=a))         # a change to one already waiting is taken
    assert ft.pending["A-0"][1].geometry["coordinates"][1] == 36.2


# --- settings ---------------------------------------------------------------------------------------------

def test_an_empty_status_file_is_the_usual_one(tmp_path):
    """Left empty, nothing wrote the status file, and Docker's health check, which looks for status.json,
    said unhealthy for good."""
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {"host": "x", "channels": {"main": {}}},
                                                          "status_file": ""}), encoding="utf-8")
    cfg = load_config(tmp_path / "config.yaml", check=False)
    assert Path(cfg["status_file"]) == tmp_path / "status.json"
