"""The nineteenth review: setting it up from scratch as a new user would. A certificate loaded on the TAK screen
not taking effect, a red error on the Maps screen for the normal case of no account, an empty connection name
on a new install, and notes drawn in the color of errors."""
import asyncio
import json
import os
import re
import time

import yaml
from aiohttp.test_utils import TestClient, TestServer

from caltopo_tak_bridge.bridge import Bridge
from caltopo_tak_bridge.config import load_config
from caltopo_tak_setup import auth
from caltopo_tak_setup import web as w

from .test_outages import ROOT


def _signed_in(tmp_path, data):
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    (tmp_path / "setup-page.json").write_text(json.dumps({"password_hash": auth.hash_password("correct horse 1")}))
    page = w.Page(tmp_path / "config.yaml")
    return page, auth.password_tag(page.settings()["password_hash"])


async def _get(page, tag, path):
    async with TestClient(TestServer(w.make_app(page))) as c:
        s = c.server.app[w.SESSIONS]
        c.session.cookie_jar.update_cookies({w.COOKIE: s.start("t", tag)})
        r = await c.get(path)
        assert r.status == 200
        return await r.text()


def test_a_new_certificate_under_the_same_name_makes_the_bridge_reconnect(tmp_path):
    """Before: loading a new certificate authority or bridge certificate on the TAK screen keeps the file's name,
    so the settings didn't change and the bridge stayed connected with the old one. A wrong certificate authority
    loaded by mistake didn't show on the Status screen until the next restart, hours or days later."""
    files = {n: tmp_path / f"{n}.pem" for n in ("ca", "cert", "key")}
    for f in files.values():
        f.write_text("old")
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {
        "host": "x", "ca_file": str(files["ca"]),
        "channels": {"main": {"cert_file": str(files["cert"]), "key_file": str(files["key"])}}}}), encoding="utf-8")
    b = Bridge(load_config(tmp_path / "config.yaml", check=False))

    async def nothing_changed():
        try:
            await asyncio.wait_for(b._watch_once(), 2.6)
            return True
        except asyncio.TimeoutError:
            return False

    async def replaced(name):
        files[name].write_text("new")
        later = time.time() + 5
        os.utime(files[name], (later, later))
        return await asyncio.wait_for(b._watch_once(), 8)

    assert asyncio.run(nothing_changed()) is False         # no change: it keeps watching and doesn't reconnect
    assert asyncio.run(replaced("ca")) is True and b.reconnect.is_set()
    b.reconnect.clear()
    assert asyncio.run(replaced("cert")) is True and b.reconnect.is_set()


def test_the_maps_screen_without_an_account_explains_rather_than_shows_an_error(tmp_path):
    """Before: with no CalTopo account connected (the normal case for maps added by ID), the Maps screen opened
    with a red "The team's map list couldn't be read: no team ID is set", every map said "not in the team's
    list", and "Read the map list again" did nothing useful."""
    page, tag = _signed_in(tmp_path, {"tak": {"host": "x", "channels": {"main": {}}},
                                      "maps": [{"id": "ABC123", "title": "Search"}]})
    html = asyncio.run(_get(page, tag, "/maps"))
    assert "flash bad" not in html and "couldn't be read" not in html
    assert "not in the team's list" not in html and "Read the map list again" not in html
    assert 'class="flash info"' in html and "Add each map by its ID" in html and "ABC123" in html


def test_a_new_install_offers_the_connection_name_still_waiting_for_its_certificate(tmp_path):
    """Before: settings made from the example file already name a connection "main" with no certificate yet, so the
    TAK screen listed "main - file missing" but left the Name box empty, and the browser refused to load the
    certificate until a name was typed."""
    page, tag = _signed_in(tmp_path, {"tak": {"host": "x", "channels": {"main": {"cert_file": "certs/caltopo.pem"}}}})
    html = asyncio.run(_get(page, tag, "/tak"))
    assert re.search(r'name="name" value="main"', html)


def test_notes_and_errors_have_different_colors():
    """Before: a note (such as "connect your account to pick maps from a list") was edged in the page's accent
    color, which is almost the red of an error, so it read as something wrong."""
    css = (ROOT / "caltopo_tak_setup" / "static" / "page.css").read_text(encoding="utf-8")
    info = re.search(r"\.flash\.info\s*\{[^}]*border-color:\s*var\(--(\w+)\)", css).group(1)
    assert info not in ("accent", "bad")
    assert css.count(f"--{info}:") == 2                 # set for both the light and the dark look

