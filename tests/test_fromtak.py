"""Items drawn in TAK to CalTopo."""
import asyncio
import socket

from caltopo_tak_bridge.caltopo import CalTopoClient
from caltopo_tak_bridge.config import DEFAULTS, map_settings, merge
from caltopo_tak_bridge.fromtak import FromTak, TakItem, parse

from .sample_maps import maps

PARENT = '<link uid="ANDROID-1" production_time="t" type="a-f-G-U-C" parent_callsign="ALPHA-1" relation="p-p"/>'


def marker(uid="M-1", lat=36.0, lon=-86.5, name="Rally point", parent=PARENT, typ="b-m-p-s-m", how="h-g-i-g-o"):
    return (f'<event version="2.0" uid="{uid}" type="{typ}" time="t" start="t" stale="t" how="{how}">'
            f'<point lat="{lat}" lon="{lon}" hae="0" ce="9" le="9"/><detail><contact callsign="{name}"/>{parent}'
            '<color argb="-65536"/><remarks>meet here</remarks></detail></event>')


def drawing(uid="D-1", closed=True):
    pts = [(36.0, -86.5), (36.01, -86.5), (36.01, -86.49)] + ([(36.0, -86.5)] if closed else [])
    links = "".join(f'<link point="{a},{b}"/>' for a, b in pts)
    return (f'<event version="2.0" uid="{uid}" type="u-d-f" time="t" start="t" stale="t" how="h-e">'
            f'<point lat="36.0" lon="-86.5" hae="0" ce="9" le="9"/><detail><contact callsign="Search area"/>{links}'
            f'<strokeColor value="-16776961"/><strokeWeight value="3.0"/><fillColor value="1677721855"/>'
            f'<creator uid="ANDROID-1" callsign="ALPHA-1" time="t" type="a-f-G-U-C"/></detail></event>')


def test_parse_takes_only_what_tak_users_made():
    m = parse(marker())
    assert isinstance(m, TakItem) and m.cls == "Marker" and m.geometry["coordinates"] == [-86.5, 36.0]
    assert m.properties["title"] == "Rally point" and m.properties["marker-color"] == "FF0000"
    assert "meet here" in m.properties["description"] and "ALPHA-1" in m.properties["description"]
    assert parse(marker(parent="")) is None                         # a feed's item: no TAK user made it
    assert parse(marker(uid="CalTopo-MAP01-M-HELI")) is None        # the bridge's own item
    d = parse(drawing())
    assert d.cls == "Shape" and d.geometry["type"] == "Polygon" and d.properties["stroke"] == "#0000FF"
    assert parse(drawing(closed=False)).geometry["type"] == "Polygon"   # has a fill, so it's an area
    dele = ('<event version="2.0" uid="x" type="t-x-d-d" time="t" start="t" stale="t" how="h-g-i-g-o">'
            '<point lat="0" lon="0" hae="0" ce="9" le="9"/><detail><link uid="M-1" relation="none" type="none"/>'
            '<__forcedelete/></detail></event>')
    assert parse(dele) == "M-1"


def test_writes_adds_updates_and_deletes(tmp_path):
    import tools.mock_caltopo as mock
    from aiohttp import web

    with socket.socket() as so:
        so.bind(("127.0.0.1", 0))
        port = so.getsockname()[1]

    async def go():
        app = mock.make_app(maps())
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", port).start()
        cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}}})
        cfg["maps"] = [{"id": "MAP01", "title": "T", "send_tak_items": True}, {"id": "MAP02", "title": "Off"}]
        ft = FromTak(cfg, tmp_path)
        ft.maps = [map_settings(cfg, m) for m in cfg["maps"]]
        ft.client = CalTopoClient(f"http://127.0.0.1:{port}", "TEAM1", mock.CRED_ID, mock.CRED_SECRET)
        ft.start()
        try:
            ft.on_cot("main", marker())
            ft.on_cot("main", drawing())
            ft.on_cot("main", marker(uid="FEED-1", parent=""))
            await asyncio.sleep(3)
            ft.on_cot("main", marker(lat=36.2))                 # moved in TAK
            ft.on_cot("main", drawing())                        # sent again, unchanged
            await asyncio.sleep(3)
            ft.on_cot("main", '<event version="2.0" uid="d" type="t-x-d-d" time="t" start="t" stale="t" how="h-g-i-g-o">'
                              '<point lat="0" lon="0" hae="0" ce="9" le="9"/><detail><link uid="M-1"/></detail></event>')
            await asyncio.sleep(3)
        finally:
            await ft.stop()
            await ft.client.close()
            await runner.cleanup()
        store = app["store"]
        kinds = [(m, c, f is not None) for m, c, f in store.writes]
        assert kinds == [("POST", "Folder", False), ("POST", "Marker", False), ("POST", "Shape", False),
                         ("POST", "Marker", True), ("DELETE", "Marker", True)]
        feats = store.maps["MAP01"]["features"]
        shapes = [f for f in feats.values() if f["properties"]["class"] == "Shape" and f["properties"]["title"] == "Search area"]
        assert len(shapes) == 1 and shapes[0]["properties"]["folderId"]
        assert not any(f["properties"].get("title") == "Rally point" for f in feats.values())
        assert store.bad_signatures == 0
        assert ft.made_here("MAP01") >= {shapes[0]["id"]}
        assert (tmp_path / "from-tak.json").exists()
        assert ft.stats == {"added": 2, "updated": 1, "deleted": 1, "failed": 0}

    asyncio.run(go())


def test_without_credential_nothing_is_written(tmp_path):
    cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}}})
    cfg["maps"] = [{"id": "MAP01", "title": "T", "send_tak_items": True}]
    ft = FromTak(cfg, tmp_path)
    ft.maps = [map_settings(cfg, m) for m in cfg["maps"]]
    ft.client = CalTopoClient("http://127.0.0.1:9", "", "", "")

    async def go():
        ft.on_cot("main", marker())
        ft.start()
        await asyncio.sleep(2.5)
        await ft.stop()
    asyncio.run(go())
    assert not ft.pending and ft.stats["added"] == 0


def test_tak_icons_become_caltopo_symbols():
    import json
    from caltopo_tak_bridge import icons
    d = json.loads(icons.ICONS_FILE.read_text())
    bridge = d["icons"]["bridge"]
    xml = marker().replace('<color argb="-65536"/>', f'<usericon iconsetpath="{bridge}"/>')
    assert parse(xml).properties["marker-symbol"] == "reference-bridge"
    other_uid = "/".join(["another-iconset-uid"] + bridge.split("/")[1:])     # same picture, other set uid
    assert icons.caltopo_marker(other_uid)[0] == "reference-bridge"
    pin = marker().replace('<color argb="-65536"/>', '<usericon iconsetpath="x/Google/grn-pushpin.png"/>')
    p = parse(pin).properties
    assert (p["marker-symbol"], p["marker-color"]) == ("point", "00C000")
    hostile = marker(typ="a-h-G").replace('<color argb="-65536"/>', "")
    assert parse(hostile).properties["marker-color"] == "FF0000"


def test_item_deleted_in_caltopo_is_added_again_and_outages_back_off(tmp_path):
    import tools.mock_caltopo as mock
    from aiohttp import web

    with socket.socket() as so:
        so.bind(("127.0.0.1", 0))
        port = so.getsockname()[1]

    async def go():
        app = mock.make_app(maps())
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", port).start()
        cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}},
                               "defaults": {"tak_items_folder": ""}})
        cfg["maps"] = [{"id": "MAP01", "title": "T", "send_tak_items": True}]
        ft = FromTak(cfg, tmp_path)
        ft.maps = [map_settings(cfg, m) for m in cfg["maps"]]
        ft.client = CalTopoClient(f"http://127.0.0.1:{port}", "TEAM1", mock.CRED_ID, mock.CRED_SECRET)
        ft.start()
        try:
            ft.on_cot("main", marker())
            await asyncio.sleep(2.5)
            fid = ft.items["M-1"]["MAP01"]["id"]
            app["store"].maps["MAP01"]["features"].pop(fid)          # someone deletes it in CalTopo
            ft.on_cot("main", marker(lat=36.3))                       # then it moves in TAK
            await asyncio.sleep(2.5)
            assert ft.items["M-1"]["MAP01"]["id"] != fid
            await runner.cleanup()                                    # CalTopo goes away
            ft.on_cot("main", marker(lat=36.4))
            # Waits for the failure rather than a fixed time: a refused connection takes about 2 seconds on
            # Windows, which used up a fixed wait before it was counted.
            for _ in range(100):
                if ft.backoff.failures:
                    break
                await asyncio.sleep(0.1)
            assert ft.backoff.failures == 1
        finally:
            await ft.stop()
            await ft.client.close()
    asyncio.run(go())


def test_degenerate_drawings():
    one = drawing().replace('<link point="36.01,-86.5"/><link point="36.01,-86.49"/>', "")
    assert parse(one) is None                                       # one point, twice: nothing to draw
    two = drawing().replace('<link point="36.01,-86.49"/>', "")
    assert parse(two).geometry["type"] == "LineString"              # two points can't be an area
