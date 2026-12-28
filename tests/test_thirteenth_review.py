"""The thirteenth review: what grows over a long search, TAK users whose callsigns make the same locator
ID, and the Maps and To CalTopo screens' saving."""
import asyncio
import json
import time

import yaml
from aiohttp.test_utils import TestClient, TestServer

from caltopo_tak_bridge import cot, fromtak, positions
from caltopo_tak_bridge.config import DEFAULTS, load_config, merge
from caltopo_tak_setup import auth
from caltopo_tak_setup import web as w

from .test_fromtak import marker


def test_the_log_screen_reads_only_the_end_of_a_big_log(tmp_path):
    log = tmp_path / "bridge.log"
    with log.open("w", encoding="utf-8") as fh:
        for i in range(100_000):
            fh.write(f"2026-12-18 line {i} " + "x" * 40 + "\n")
    lines = w._tail(log)
    assert len(lines) == 200 and lines[-1].startswith("2026-12-18 line 99999 ")
    assert all(x.startswith("2026-12-18 line ") for x in lines)          # no half line at the top


def test_very_long_names_and_descriptions_are_cut_for_tak():
    xml = cot.point(uid="u", cot_type="a-f-G", lat=36, lon=-86, callsign="N" * 5000, remarks="R" * 100_000,
                    stale_seconds=60)
    assert len(xml) < cot.MAX_NAME + cot.MAX_REMARKS + 2000 and "\u2026" in xml
    xml = cot.shape(uid="u", points=[(36, -86), (36.1, -86)], closed=False, callsign="N" * 5000, remarks="R" * 100_000,
                    stroke=-1, stale_seconds=60)
    assert len(xml) < cot.MAX_NAME + cot.MAX_REMARKS + 2000


def _pli(uid, callsign, lat=36.1):
    return (f'<event version="2.0" uid="{uid}" type="a-f-G-U-C" how="m-g"><point lat="{lat}" lon="-86"/>'
            f'<detail><contact callsign="{callsign}"/><__group name="Cyan"/></detail></event>')


def _sender():
    cfg = merge(DEFAULTS, {"to_caltopo": {"enabled": True, "connect_key": "KEY1"}})
    return positions.PositionSender(cfg)


def test_two_users_whose_callsigns_make_the_same_locator_id_dont_share_a_track():
    """"Alpha 1" and "ALPHA-1" both become ALPHA1. Before, both were sent to the one locator, so its track
    jumped back and forth between two people."""
    ps = _sender()
    ps.on_cot("main", _pli("A", "Alpha 1"))
    time.sleep(0.01)
    ps.on_cot("main", _pli("B", "ALPHA-1", lat=36.5))
    due = ps.due(time.time())
    assert [u.callsign for u in due] == ["Alpha 1"]
    st = {u["callsign"]: u for u in ps.status({})["users"]}
    assert st["ALPHA-1"]["clash"] == "Alpha 1" and st["Alpha 1"]["clash"] == ""


def test_someone_who_moved_to_a_new_phone_keeps_being_sent():
    """The same callsign from a new device (a new TAK ID) carries on once the old device has gone quiet."""
    ps = _sender()
    ps.on_cot("main", _pli("OLD-PHONE", "Medic 2"))
    ps.users["OLD-PHONE"].seen -= 600                  # quiet for 10 minutes
    ps.users["OLD-PHONE"].sent_at = ps.users["OLD-PHONE"].seen
    ps.on_cot("main", _pli("NEW-PHONE", "Medic 2"))
    assert [u.uid for u in ps.due(time.time())] == ["NEW-PHONE"]


def test_the_to_caltopo_screen_says_who_isnt_sent_and_why():
    users = [{"callsign": "Alpha 1", "chosen": True, "sent": 3, "maps": ["M"], "clash": "", "locator": "K-ALPHA1"},
             {"callsign": "ALPHA-1", "chosen": True, "sent": 0, "maps": [], "clash": "Alpha 1", "locator": "K-ALPHA1"},
             {"callsign": "Medic 2", "chosen": True, "sent": 0, "maps": [], "clash": "Medic 2", "locator": "K-MEDIC2"}]
    tc = merge(DEFAULTS, {})["to_caltopo"] | {"enabled": True}
    html = w._checks(tc, {"tak": {}}, {"users": users})
    assert "<b>Alpha 1</b> and <b>ALPHA-1</b>" in html and "two devices at once" in html


def test_from_tak_keeps_a_short_fingerprint_and_skips_damaged_entries(tmp_path):
    (tmp_path / "from-tak.json").write_text(json.dumps({
        "M-1": {"MAP01": {"id": "F1", "cls": "Marker", "fp": "x"}, "MAP02": "junk", "MAP03": {"id": 5}},
        "M-2": "junk", "M-3": [1]}))
    cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}}})
    ft = fromtak.FromTak(cfg, tmp_path)
    assert ft.items == {"M-1": {"MAP01": {"id": "F1", "cls": "Marker", "fp": "x"}}}
    assert ft.made_here("MAP01") == {"F1"}

    class Client:
        signed = True

        async def request(self, method, path, body=None):
            return {"id": "NEW1"}

        async def since(self, mid, ts):
            return {"state": {"features": []}}
    cfg["maps"] = [{"id": "MAP09", "send_tak_items": True, "tak_items_folder": ""}]
    from caltopo_tak_bridge.config import map_settings
    ft.maps, ft.client = [map_settings(cfg, cfg["maps"][0])], Client()
    item = fromtak.parse(marker(uid="BIG"))
    asyncio.run(ft._apply("BIG", "main", item))
    assert len(ft.items["BIG"]["MAP09"]["fp"]) == 32


def _signed_in(tmp_path, data):
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(data))
    (tmp_path / "setup-page.json").write_text(json.dumps({"password_hash": auth.hash_password("correct horse 1")}))
    page = w.Page(tmp_path / "config.yaml")
    return page, auth.password_tag(page.settings()["password_hash"])


def _post(page, tag, path, data):
    async def go():
        async with TestClient(TestServer(w.make_app(page))) as c:
            s = c.server.app[w.SESSIONS]
            tok = s.start("t", tag)
            c.session.cookie_jar.update_cookies({w.COOKIE: tok})
            host = f"http://{c.server.host}:{c.server.port}"
            r = await c.post(path, data=[("csrf", s.get(tok, tag)["csrf"]), *data], headers={"Origin": host},
                             allow_redirects=False)
            assert r.status == 302
            return page.flashes.pop(tok, [])
    return asyncio.run(go())


def test_adding_the_link_of_a_map_already_followed_doesnt_list_it_twice(tmp_path):
    """Before, the bridge then refused the settings, because the map was listed twice."""
    page, tag = _signed_in(tmp_path, {"tak": {"host": "x", "channels": {"main": {}}}})
    _post(page, tag, "/maps", [("follow", "ABC12"), ("follow", "ABC12"),
                               ("add_id", "https://caltopo.com/m/ABC12#14/36/-86")])
    cfg = load_config(tmp_path / "config.yaml")       # would raise "map ABC12 is listed twice"
    assert [m["id"] for m in cfg["maps"]] == ["ABC12"]


def test_a_very_long_connect_key_is_cut_to_a_usable_length(tmp_path):
    page, tag = _signed_in(tmp_path, {"tak": {"host": "x", "channels": {"main": {}}}})
    _post(page, tag, "/to-caltopo", [("connect_key", "K" * 500), ("users", "all")])
    assert len(load_config(tmp_path / "config.yaml", check=False)["to_caltopo"]["connect_key"]) == 32
