"""The twenty-fourth review: a settings file saved in Windows' older text format stopped the bridge with a Python
error, and saving the Maps screen threw away a map's settings that the screen doesn't show."""
import asyncio
import json

import pytest
import yaml
from aiohttp.test_utils import TestClient, TestServer

from caltopo_tak_bridge.config import ConfigError, load_config
from caltopo_tak_setup import auth
from caltopo_tak_setup import web as w

ANSI = b"tak:\n  host: tak.example.org\n# the team\x92s server\nmaps: []\n"     # \x92 = a curly apostrophe


def test_a_settings_file_not_saved_as_utf8_is_explained(tmp_path):
    """Before: older Notepad's "ANSI" format with one curly quote in it stopped the bridge with a Python error at
    start (in Docker, over and over), and the setup page showed a bare server error."""
    (tmp_path / "config.yaml").write_bytes(ANSI)
    with pytest.raises(ConfigError) as e:
        load_config(tmp_path / "config.yaml", check=False)
    assert "isn't saved as UTF-8" in str(e.value) and "line 3" in str(e.value)

    (tmp_path / "setup-page.json").write_text(json.dumps({"password_hash": auth.hash_password("correct horse 1")}))
    page = w.Page(tmp_path / "config.yaml")
    tag = auth.password_tag(page.settings()["password_hash"])

    async def go():
        async with TestClient(TestServer(w.make_app(page))) as c:
            c.session.cookie_jar.update_cookies({w.COOKIE: c.server.app[w.SESSIONS].start("t", tag)})
            r = await c.get("/status")
            return await r.text()
    text = asyncio.run(go())
    assert "The settings can't be read" in text and "Save As" in text


def test_the_bridge_waits_for_a_file_not_saved_as_utf8_instead_of_stopping(tmp_path, monkeypatch):
    """At start the bridge says what's wrong and waits, and carries on once the file is saved again as UTF-8."""
    from caltopo_tak_bridge import __main__ as cli
    (tmp_path / "config.yaml").write_bytes(ANSI)
    (tmp_path / "c.pem").write_text("x")
    (tmp_path / "c.key").write_text("x")
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        fixed = ANSI.replace(b"\x92", b"'").replace(b"maps: []", b"  channels:\n    main: {cert_file: c.pem, key_file: c.key}\nmaps: []")
        (tmp_path / "config.yaml").write_bytes(fixed)
    monkeypatch.setattr("time.sleep", sleep)
    cfg = cli._wait_for_settings(str(tmp_path / "config.yaml"))
    assert waits == [10] and cfg["tak"]["host"] == "tak.example.org"


def test_saving_the_maps_screen_keeps_settings_it_doesnt_show(tmp_path):
    """Before: a map's label_prefix, live_track_names and the like, typed into the settings file, were gone after
    pressing Save maps."""
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({
        "tak": {"host": "tak.example.org", "channels": {"main": {}}},
        "maps": [{"id": "MAP01", "title": "T", "label_prefix": "SAR ", "live_track_names": ["Dog team"],
                  "assignment_colors": {"DRAFT": "#000000"}}]}), encoding="utf-8")
    (tmp_path / "setup-page.json").write_text(json.dumps({"password_hash": auth.hash_password("correct horse 1")}))
    page = w.Page(tmp_path / "config.yaml")
    tag = auth.password_tag(page.settings()["password_hash"])

    async def go():
        async with TestClient(TestServer(w.make_app(page))) as c:
            s = c.server.app[w.SESSIONS]
            tok = s.start("t", tag)
            c.session.cookie_jar.update_cookies({w.COOKIE: tok})
            r = await c.post("/maps", data={"csrf": s.get(tok, tag)["csrf"], "follow": "MAP01", "m.MAP01.title": "Renamed",
                                            "m.MAP01.direction": "receive"},
                             headers={"Origin": f"http://{c.server.host}:{c.server.port}"}, allow_redirects=False)
            assert r.status == 302
    asyncio.run(go())
    m = page.cfg()["maps"][0]
    assert (m["label_prefix"], m["live_track_names"], m["assignment_colors"]) == ("SAR ", ["Dog team"], {"DRAFT": "#000000"})
    assert (m["title"], m["direction"]) == ("Renamed", "receive")          # the screen's choices still win
