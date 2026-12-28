"""The eleventh review: settings typed by hand that still stopped the bridge, CalTopo turning every
position down, very long tracks, and a TAK Server address with https:// in front."""
import asyncio
import json
import logging

import pytest
import yaml
from aiohttp.test_utils import TestClient, TestServer

from caltopo_tak_bridge import cot, positions
from caltopo_tak_bridge.__main__ import _logging
from caltopo_tak_bridge.config import DEFAULTS, ConfigError, load_config, map_settings, merge
from caltopo_tak_bridge.mapping import MAX_POINTS, Mapper
from caltopo_tak_setup import auth
from caltopo_tak_setup import web as w


def _write(tmp_path, data):
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    return tmp_path / "config.yaml"


@pytest.mark.parametrize("change, words", [
    ({"logging": {"level": "LOUD"}}, "logging.level should be one of DEBUG"),
    ({"tak": {"host": ["a", "b"]}}, "tak.host should be text"),
    ({"caltopo": {"url": {"a": 1}}}, "caltopo.url should be text"),
    ({"tak": {"channels": {"main": {"cert_file": 5.5, "key_file": ["x"]}}}}, "tak.channels.main.key_file should be text"),
    ({"caltopo": {"verify_tls": "maybe"}}, "caltopo.verify_tls should be true or false"),
    ({"to_caltopo": {"callsigns": [{"a": 1}]}}, "to_caltopo.callsigns should be a list of names"),
    ({"maps": [{"id": "ABC1", "direction": ["both"]}]}, "direction should be text"),
    ({"maps": [{"id": "ABC1", "show": {"markers": "sometimes"}}]}, "show.markers should be true or false"),
])
def test_more_mistakes_typed_into_the_settings_are_said_in_words(tmp_path, change, words):
    """Before, a word for the log level, a number for a file name or a list for the TAK Server's name
    stopped the bridge with a Python error, and Docker restarted it over and over."""
    with pytest.raises(ConfigError) as e:
        load_config(_write(tmp_path, change), check=False)
    assert words in str(e.value)


def test_values_typed_another_way_are_taken_the_way_they_were_meant(tmp_path):
    cfg = load_config(_write(tmp_path, {
        "caltopo": {"team_id": 12345, "verify_tls": "false"},
        "to_caltopo": {"connect_key": 987654, "callsigns": ["alpha", 11]},
        "logging": {"level": "debug"},
        "backoff": {"steps_seconds": ["5", "15"]},
        "tak": {"host": "x", "channels": {1: {}}},
        "maps": [{"id": "ABC1", "channel": 1, "show": {"live_tracks": "yes"}}],
    }), check=False)
    assert cfg["caltopo"]["team_id"] == "12345"
    assert cfg["caltopo"]["verify_tls"] is False            # "false" in quotes is not true
    assert cfg["to_caltopo"]["connect_key"] == "987654"
    assert cfg["to_caltopo"]["callsigns"] == ["alpha", "11"]
    assert cfg["logging"]["level"] == "DEBUG"
    assert cfg["backoff"]["steps_seconds"] == [5, 15]        # numbers, so the bridge can wait that long
    ms = map_settings(cfg, cfg["maps"][0])
    assert ms["channel"] == "1" and "1" in cfg["tak"]["channels"] and ms["show"]["live_tracks"] is True


@pytest.mark.parametrize("host, words", [
    ("https://tak.example.org", "without https://"),
    ("tak.example.org:8089", "The port goes under port:"),
    ("tak example org", "should be the server's name"),
])
def test_a_tak_server_address_that_cant_work_is_said(tmp_path, host, words):
    with pytest.raises(ConfigError) as e:
        load_config(_write(tmp_path, {"tak": {"host": host, "channels": {"main": {}}}}))
    assert words in str(e.value)


def test_a_caltopo_address_that_cant_work_is_said(tmp_path):
    with pytest.raises(ConfigError) as e:
        load_config(_write(tmp_path, {"caltopo": {"url": 5}, "tak": {"host": "x", "channels": {"main": {}}}}))
    assert "caltopo.url should look like https://caltopo.com" in str(e.value)


def test_good_addresses_still_pass(tmp_path):
    for host in ("tak.example.org", "192.168.1.20", "fd00::1"):
        load_config(_write(tmp_path, {"caltopo": {"url": "http://192.168.1.20:8080/"},
                                      "tak": {"host": host, "channels": {"main": {}}}}))


def test_the_setup_page_wont_save_a_tak_address_with_https(tmp_path):
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {"host": "x", "channels": {"main": {}}}}), encoding="utf-8")
    (tmp_path / "setup-page.json").write_text(json.dumps({"password_hash": auth.hash_password("correct horse 1")}))
    page = w.Page(tmp_path / "config.yaml")
    tag = auth.password_tag(page.settings()["password_hash"])

    async def go():
        async with TestClient(TestServer(w.make_app(page))) as c:
            s = c.server.app[w.SESSIONS]
            tok = s.start("t", tag)
            c.session.cookie_jar.update_cookies({w.COOKIE: tok})
            host = f"http://{c.server.host}:{c.server.port}"
            r = await c.post("/tak", data={"csrf": s.get(tok, tag)["csrf"], "host": "https://tak.example.org:8443",
                                           "port": "8089"}, headers={"Origin": host}, allow_redirects=False)
            assert r.status == 302
            return page.flashes.get(tok)
    flashes = asyncio.run(go())
    assert flashes and flashes[0][0] == "bad" and "without https://" in flashes[0][1]
    assert load_config(tmp_path / "config.yaml", check=False)["tak"]["host"] == "x"     # not saved


def test_a_log_file_that_cant_be_written_doesnt_stop_the_bridge(tmp_path, caplog):
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("x")
    cfg = merge(DEFAULTS, {"logging": {"file": str(blocker / "bridge.log")}})
    with caplog.at_level(logging.WARNING):
        _logging(cfg)                     # used to raise, and the bridge stopped before it began
    assert "can't write the log file" in caplog.text


def test_positions_refused_over_and_over_slow_the_bridge_down():
    """A report CalTopo turns down is skipped, so one bad callsign doesn't hold up the rest. But when every
    report is turned down, the bridge used to keep asking every few seconds, for every user."""
    cfg = merge(DEFAULTS, {"to_caltopo": {"enabled": True, "connect_key": "KEY1", "every_seconds": 2}})
    ps = positions.PositionSender(cfg)
    for i in range(8):
        ps.on_cot("main", f'<event version="2.0" uid="U{i}" type="a-f-G-U-C" how="m-g"><point lat="36.{i}" lon="-86"/>'
                          f'<detail><contact callsign="USER{i}"/><__group name="Cyan"/></detail></event>')
    asked, waits = [], []

    async def refuse(u):
        asked.append(u.callsign)
        raise ValueError("CalTopo turned down the position (403)")

    async def fail(err):
        waits.append(str(err))
        await asyncio.sleep(3600)          # a long wait, as the real back-off would do

    ps.report = refuse
    ps.backoff.fail = fail

    async def go():
        t = asyncio.create_task(ps.run())
        await asyncio.sleep(1.5)
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass
    asyncio.run(go())
    assert len(asked) == positions.REFUSED_IN_A_ROW and len(waits) == 1 and ps.state == "retrying"


def test_a_very_long_track_is_thinned_for_tak():
    cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}}})
    cfg["maps"] = [{"id": "MAP01", "show": {"finished_tracks": True}}]
    ms = map_settings(cfg, cfg["maps"][0])
    n = 12000
    coords = [[-86 + i * 1e-5, 36 + i * 1e-5, 0, 1_700_000_000_000 + i * 1000] for i in range(n)]

    class Cache:
        features = {"Shape/T1": {"id": "T1", "type": "Feature", "geometry": {"type": "LineString", "coordinates": coords},
                                 "properties": {"class": "Shape", "title": "Long track"}}}

        def folders(self):
            return {}

        def operational_periods(self):
            return {}
    items = Mapper(cfg, ms).items(Cache())
    xml = items["CalTopo-MAP01-T1"].xml
    links = xml.count("<link point=")
    assert links == MAX_POINTS
    assert '<link point="36.0000000,-86.0000000"/>' in xml                       # the first point is kept
    last = coords[-1]
    assert f'<link point="{last[1]:.7f},{last[0]:.7f}"/>' in xml                 # and the last


def test_a_large_message_in_small_pieces_is_put_together_once():
    msg = b'<event uid="big">' + b"x" * 500_000 + b'</event><event uid="next"></event>'
    split, out = cot.StreamSplitter(), []
    for i in range(0, len(msg), 1000):
        out += split.feed(msg[i:i + 1000])
    assert len(out) == 2 and out[0].startswith('<event uid="big">') and out[1] == '<event uid="next"></event>'
    split, out = cot.StreamSplitter(), []
    small = b'<event a="1">abc</event><event b="2">d</event>'
    for i in range(len(small)):
        out += split.feed(small[i:i + 1])
    assert out == ['<event a="1">abc</event>', '<event b="2">d</event>']
