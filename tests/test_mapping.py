import copy
import time
import xml.etree.ElementTree as ET

from caltopo_tak_bridge import icons
from caltopo_tak_bridge.caltopo import MapCache, sign
from caltopo_tak_bridge.config import DEFAULTS, map_settings, merge
from caltopo_tak_bridge.mapping import Mapper

from .sample_maps import maps


def cfg_with(_tak=None, **map_over):
    cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}, "tracks": {}}, **(_tak or {})}})
    cfg["maps"] = [{"id": "MAP01", "title": "Training search", **map_over}]
    return cfg


def items_for(_tak=None, **map_over):
    cfg = cfg_with(_tak, **map_over)
    ms = map_settings(cfg, cfg["maps"][0])
    cache = MapCache("MAP01")
    data = maps()["MAP01"]
    cache.apply({"timestamp": 1, "state": {"features": data["features"]}}, full=True)
    return Mapper(cfg, ms).items(cache)


def by_fid(items):
    return {it.uid.split("-", 2)[2]: it for it in items.values()}


def test_default_filters_leave_out_live_and_finished_tracks():
    got = by_fid(items_for())
    kinds = {it.kind for it in got.values()}
    assert "live_tracks" not in kinds and "finished_tracks" not in kinds
    assert {"M-HELI", "M-ROAD", "M-DOT", "M-SMS", "L-ROUTE", "A-AREA", "AS-12", "AS-13", "C-1"} <= set(got)
    assert "T-OLD" not in got and "LT-1" not in got


def test_every_message_is_well_formed():
    for it in items_for(show={"live_tracks": True, "finished_tracks": True}).values():
        ev = ET.fromstring(it.xml)
        assert ev.tag == "event" and ev.get("uid") == it.uid and ev.find("point") is not None


def test_live_track_trail_is_cut_to_trail_minutes():
    got = by_fid(items_for(show={"live_tracks": True}, track_display="trail", trail_minutes=15))
    assert got["LT-1"].kind == "live_tracks"
    trail = ET.fromstring(got["LT-1-trail"].xml)
    n = len(trail.findall("detail/link"))
    assert 14 <= n <= 17, n
    assert "LT-OFF" not in got          # stopped reporting hours ago
    assert "LF-1" in got                # a line in the "Live Tracks" folder counts as a live track


def test_position_only_and_full_track():
    assert "LT-1-trail" not in by_fid(items_for(show={"live_tracks": True}, track_display="position"))
    full = by_fid(items_for(show={"live_tracks": True}, track_display="full"))
    assert len(ET.fromstring(full["LT-1-trail"].xml).findall("detail/link")) == 40


def test_tracks_channel():
    got = by_fid(items_for(show={"live_tracks": True}, tracks_channel="tracks"))
    assert got["LT-1"].channel == "tracks" and got["M-HELI"].channel == "main"


def test_folder_filters():
    assert set(by_fid(items_for(folders_only=["hazards"]))) == {"M-ROAD"}
    assert "M-ROAD" not in by_fid(items_for(folders_skip=["Hazards"]))


def test_age_filter():
    cfg = cfg_with(max_age_hours=1)
    ms = map_settings(cfg, cfg["maps"][0])
    data = copy.deepcopy(maps()["MAP01"])
    for f in data["features"]:
        if f["id"] == "M-DOT":
            f["properties"]["updated"] = int((time.time() - 7200) * 1000)
    cache = MapCache("MAP01")
    cache.apply({"state": {"features": data["features"]}}, full=True)
    assert "M-DOT" not in by_fid(Mapper(cfg, ms).items(cache))


def test_assignment_label_colour_and_details():
    ev = ET.fromstring(by_fid(items_for())["AS-12"].xml)
    assert ev.find("detail/contact").get("callsign") == "A 12 - In progress"
    remarks = ev.find("detail/remarks").text
    assert "OP 1 Day" in remarks and "GROUND x4" in remarks and "155.160" in remarks
    assert ev.find("detail/labels_on").get("value") == "true"
    assert ev.find("detail/fillColor") is not None


def test_icons_follow_the_node_red_tables():
    got = by_fid(items_for({"caltopo_icons": False}))
    heli = ET.fromstring(got["M-HELI"].xml)
    assert heli.find("detail/usericon").get("iconsetpath") == icons.tables()["_symbols"]["airops-helibase"]
    road = ET.fromstring(got["M-ROAD"].xml)
    assert road.find("detail/usericon").get("iconsetpath") == icons.tables()["icons"]["bridgeHazard"]
    dot = ET.fromstring(got["M-DOT"].xml)
    assert dot.find("detail/usericon") is None and dot.get("type") == "b-m-p-s-m"
    sms = ET.fromstring(got["M-SMS"].xml)
    assert sms.find("detail/contact").get("phone") == "+16155551234"
    assert icons.resolve("airops-helibase", "") and icons.resolve("nonsense-symbol", "") == icons.tables()["icons"]["fallback"]


def test_caltopo_icon_set_gives_caltopo_pictures():
    uid = icons.tables()["caltopo_set"]["uid"]
    got = by_fid(items_for())                 # on unless the settings turn it off
    path = {k: ET.fromstring(got[k].xml).find("detail/usericon").get("iconsetpath") for k in ("M-HELI", "M-ROAD", "M-DOT")}
    assert path["M-HELI"] == f"{uid}/CalTopo/airops-helibase.png"
    assert path["M-ROAD"] == icons.tables()["icons"]["bridgeHazard"]     # a plain dot: its title still wins
    assert path["M-DOT"] == f"{uid}/CalTopo/point-green.png"              # 00FF00 is nearest the set's green
    assert ET.fromstring(got["M-DOT"].xml).get("type") == "a-f-G"
    # Both spellings CalTopo uses keep their case, and symbols the set doesn't have use the old tables.
    assert icons.resolve("aircraft_jet-twin-engine", caltopo_set=True) == f"{uid}/CalTopo/Aircraft_jet-twin-engine.png"
    assert icons.resolve("nonsense-symbol", caltopo_set=True) == icons.tables()["icons"]["fallback"]
    assert icons.resolve("flag-1", caltopo_set=True, color="nothex") == f"{uid}/CalTopo/flag-1.png"


def test_every_icon_the_bridge_names_is_in_the_caltopo_set():
    s = icons.tables()["caltopo_set"]
    names = set(s["symbols"]) | {f"{sh}-{c}" for sh in s["shapes"] for c in icons.tables()["palette"]}
    assert len(names) == 572        # what CloudTAK lists for the set
    for sym in s["symbols"]:
        for color in (None, "FF0000", "8000FF", "000000"):
            p = icons._from_set(sym.lower(), icons._palette_name(color), "")
            assert p.split("/", 2)[2][:-4] in names, p


def test_caltopo_set_icons_from_tak_come_back_as_caltopo_symbols():
    uid = icons.tables()["caltopo_set"]["uid"]
    assert icons.caltopo_marker(f"{uid}/CalTopo/aed.png") == ("aed", None)
    assert icons.caltopo_marker(f"{uid}/CalTopo/point-orange.png") == ("point", "FF8000")
    assert icons.caltopo_marker(f"{uid}:CalTopo/flag-1-blue") == ("flag-1", "0000FF")       # CloudTAK's way
    assert icons.caltopo_marker("other-uid/CalTopo/Aircraft_jet-twin-engine.png") == ("Aircraft_jet-twin-engine", None)
    assert icons.caltopo_marker(f"{uid}/CalTopo/not-in-set.png", "a-h-G") == ("point", "FF0000")


def test_signature_matches_caltopo_python():
    # Same recipe as the caltopo-python library: HMAC-SHA256 over "METHOD path\nexpires\nbody".
    import base64
    import hashlib
    import hmac
    secret = base64.b64encode(b"k" * 32).decode()
    want = base64.b64encode(hmac.new(b"k" * 32, b"GET /api/v1/map/AB/since/0\n123\n", hashlib.sha256).digest()).decode()
    assert sign(secret, "GET", "/api/v1/map/AB/since/0", 123) == want
    want_post = base64.b64encode(hmac.new(b"k" * 32, b'POST /p\n9\n{"a":1}', hashlib.sha256).digest()).decode()
    assert sign(secret, "post", "/p", 9, '{"a":1}') == want_post


def test_live_tracks_are_round_team_dots():
    got = by_fid(items_for(show={"live_tracks": True}))
    ev = ET.fromstring(got["LT-1"].xml)
    assert ev.find("detail/__group").get("name") == "Cyan" and ev.get("type") == "a-f-G-U-C"
    plain = ET.fromstring(by_fid(items_for(show={"live_tracks": True}, live_track_team=""))["LT-1"].xml)
    assert plain.find("detail/__group") is None


def test_characters_xml_cant_hold_are_removed():
    from caltopo_tak_bridge import cot
    xml = cot.point(uid="u\x01", cot_type="a-f-G", lat=36.0, lon=-86.0, callsign="Bad\x0bname\x1b",
                    remarks="line\x00 one\x07 & <two>", stale_seconds=60)
    ev = ET.fromstring(xml)
    assert ev.find("detail/contact").get("callsign") == "Badname"
    assert ev.find("detail/remarks").text == "line one & <two>"


def test_bad_positions_from_tak_are_left_out():
    from caltopo_tak_bridge.fromtak import parse
    xml = ('<event version="2.0" uid="M" type="b-m-p-s-m" time="t" start="t" stale="t" how="h-g-i-g-o">'
           '<point lat="nan" lon="-86.5" hae="0" ce="9" le="9"/><detail><contact callsign="x"/>'
           '<link uid="A" relation="p-p" parent_callsign="P"/></detail></event>')
    assert parse(xml) is None and parse(xml.replace('"nan"', '"95"')) is None
