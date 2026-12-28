"""TAK user positions to CalTopo: picking out positions, choosing users, sending, and not echoing back."""
import asyncio
import copy
import socket
import time

from caltopo_tak_bridge.caltopo import MapCache
from caltopo_tak_bridge.config import DEFAULTS, map_settings, merge, validate
from caltopo_tak_bridge.mapping import Mapper
from caltopo_tak_bridge.positions import PositionSender, caltopo_device, is_ours, parse_pli

from .sample_maps import maps


def pli(uid="ANDROID-1", callsign="ALPHA-1", group="Cyan", lat=36.1627, lon=-86.7816, typ="a-f-G-U-C", takv=True):
    grp = f'<__group name="{group}" role="Team Member"/>' if group else ""
    tv = '<takv platform="ATAK-CIV" version="5.2"/>' if takv else ""
    return (f'<event version="2.0" uid="{uid}" type="{typ}" time="t" start="t" stale="t" how="m-g">'
            f'<point lat="{lat}" lon="{lon}" hae="0" ce="5" le="5"/><detail><contact callsign="{callsign}"/>{grp}{tv}</detail></event>')


def cfg(**tc):
    c = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}},
                         "to_caltopo": {"enabled": True, "connect_key": "TAKTEST1", **tc}})
    return c


def test_parse_pli_takes_only_tak_users():
    p = parse_pli(pli())
    assert (p.callsign, p.group, round(p.lat, 4)) == ("ALPHA-1", "Cyan", 36.1627)
    assert parse_pli(pli(uid="CalTopo-MAP01-LT-1")) is None            # the bridge's own live tracks
    assert parse_pli(pli(typ="b-m-p-s-m")) is None                     # a marker
    assert parse_pli(pli(group="", takv=False)) is None                # no team, no TAK app: not a user
    assert parse_pli(pli(lat=0, lon=0)) is None                        # no GPS fix
    assert parse_pli("<event><bad") is None


def test_device_ids_and_echo_check():
    assert caltopo_device("tak-test 1", "ALPHA-1") == "FLEET:TAKTEST1-ALPHA1"
    assert is_ours("FLEET:TAKTEST1-ALPHA1", "TAKTEST1")
    assert not is_ours("FLEET:OTHER-ALPHA1", "TAKTEST1")
    assert not is_ours("FLEET:TAKTEST1-X", "")


def test_choosing_users_and_rate():
    s = PositionSender(cfg(users="chosen", callsigns=["bravo"], groups=["Cyan"], every_seconds=10, still_seconds=60,
                           min_move_meters=5))
    s.on_cot("main", pli("U1", "Alpha", "Cyan"))
    s.on_cot("main", pli("U2", "Bravo", "Red"))
    s.on_cot("main", pli("U3", "Charlie", "Red"))
    now = time.time()
    assert {u.callsign for u in s.due(now)} == {"Alpha", "Bravo"}
    for u in s.due(now):
        u.sent_at, u.sent_where = now, (u.lat, u.lon)
    s.on_cot("main", pli("U1", "Alpha", "Cyan", lat=36.1628))        # about 11 m
    s.on_cot("main", pli("U2", "Bravo", "Red", lat=36.16271))        # about 1 m
    assert s.due(now + 5) == []                                        # too soon
    assert [u.callsign for u in s.due(now + 11)] == ["Alpha"]         # moved enough
    assert {u.callsign for u in s.due(now + 61)} == {"Alpha", "Bravo"}   # still, but due a keep-alive


def test_validate_needs_a_key():
    c = cfg(connect_key="")
    assert any("connect_key" in p for p in validate(c))


def test_bridge_does_not_send_tak_users_back_to_tak():
    c = cfg()
    c["maps"] = [{"id": "MAP01", "title": "T", "show": {"live_tracks": True}}]
    ms = map_settings(c, c["maps"][0])
    data = copy.deepcopy(maps()["MAP01"])
    ours = copy.deepcopy(next(f for f in data["features"] if f["id"] == "LT-1"))
    ours["id"] = "LT-TAK"
    ours["properties"]["deviceId"] = "FLEET:TAKTEST1-ALPHA1"
    data["features"].append(ours)
    cache = MapCache("MAP01")
    cache.apply({"timestamp": 1, "state": {"features": data["features"]}}, full=True)
    uids = Mapper(c, ms).items(cache)
    assert "CalTopo-MAP01-LT-1" in uids and "CalTopo-MAP01-LT-TAK" not in uids


def test_sends_to_caltopo_tracker_link():
    import tools.mock_caltopo as mock
    from aiohttp import web

    with socket.socket() as so:
        so.bind(("127.0.0.1", 0))
        port = so.getsockname()[1]

    async def go():
        data = maps()
        data["MAP01"]["features"].append({"type": "Feature", "id": "LT-TAK",
                                          "geometry": {"type": "LineString", "coordinates": []},
                                          "properties": {"class": "LiveTrack", "title": "ALPHA-1",
                                                         "deviceId": "FLEET:TAKTEST1-ALPHA1"}})
        app = mock.make_app(data, allow_unsigned=True)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", port).start()
        c = cfg(every_seconds=2)
        c["caltopo"]["url"] = f"http://127.0.0.1:{port}"
        s = PositionSender(c)
        s.start()
        try:
            s.on_cot("main", pli())
            await asyncio.sleep(2.5)
            s.on_cot("main", pli(lat=36.0090))
            await asyncio.sleep(3)
        finally:
            await s.stop()
            await runner.cleanup()
        store = app["store"]
        assert [r[:2] for r in store.reports] == [("TAKTEST1", "ALPHA1")] * 2
        track = store.maps["MAP01"]["features"]["LT-TAK"]["geometry"]["coordinates"]
        assert len(track) == 2 and abs(track[-1][1] - 36.009) < 1e-6
        st = s.status({"FLEET:TAKTEST1-ALPHA1": ["Training search"]})
        assert st["sent"] == 2 and st["users"][0]["locator"] == "TAKTEST1-ALPHA1"
        assert st["users"][0]["maps"] == ["Training search"]

    asyncio.run(go())


def test_ping_is_valid_cot_and_announce_needs_a_spot():
    import xml.etree.ElementTree as ET
    from caltopo_tak_bridge.tak import ping
    ev = ET.fromstring(ping("caltopo-tak-bridge-main"))
    assert ev.get("type") == "t-x-c-t" and ev.find("point") is not None
    c = cfg(announce=True)
    assert any("announce_lat" in p for p in validate(c))
    sent = []
    s = PositionSender(cfg(announce=True, announce_lat=36.0, announce_lon=-86.5))
    s.send = lambda ch, xml: sent.append((ch, xml))
    s.announce()
    s.announce()                      # not again within a minute
    assert len(sent) == 1 and 'callsign="CalTopo Bridge"' in sent[0][1] and "__group" in sent[0][1]


def test_pli_with_only_an_endpoint_counts():
    xml = ('<event version="2.0" uid="WT-1" type="a-f-G-U-C" time="t" start="t" stale="t" how="m-g">'
           '<point lat="36.1" lon="-86.6" hae="0" ce="5" le="5"/><detail>'
           '<contact callsign="WinTAK 1" endpoint="*:-1:stcp"/></detail></event>')
    assert parse_pli(xml).callsign == "WinTAK 1"
