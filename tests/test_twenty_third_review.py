"""The twenty-third review: a delete made in TAK while its item was still on its way to CalTopo was ignored, so the
item stayed on CalTopo."""
import asyncio

from caltopo_tak_bridge.config import DEFAULTS, map_settings, merge
from caltopo_tak_bridge.fromtak import FromTak

from .test_fromtak import marker

DELETE_M1 = ('<event version="2.0" uid="d" type="t-x-d-d" time="t" start="t" stale="t" how="h-g-i-g-o">'
             '<point lat="0" lon="0" hae="0" ce="9" le="9"/><detail><link uid="M-1"/></detail></event>')


class SlowCalTopo:
    """Stands in for CalTopo. A new item can be held back, as if CalTopo were slow to answer."""
    signed, closed = True, False

    def __init__(self):
        self.writes, self.made = [], 0
        self.gate = asyncio.Event()
        self.gate.set()
        self.started = asyncio.Event()

    async def request(self, method, path, body=None):
        self.writes.append((method, path))
        if method == "POST" and path.count("/") == 5:          # /api/v1/map/<id>/<class>: a new item
            self.started.set()
            await self.gate.wait()
            self.made += 1
            return {"id": f"F{self.made}"}
        return {}


def _from_tak(tmp_path):
    cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}}, "defaults": {"tak_items_folder": ""}})
    cfg["maps"] = [{"id": "MAP01", "title": "T", "send_tak_items": True}]
    ft = FromTak(cfg, tmp_path)
    ft.maps = [map_settings(cfg, m) for m in cfg["maps"]]
    ft.client = SlowCalTopo()
    return ft


def _left_on_caltopo(writes):
    made = sum(1 for m, p in writes if m == "POST" and p.count("/") == 5)
    deleted = sum(1 for m, _ in writes if m == "DELETE")
    return made - deleted


def test_a_delete_while_the_item_waits_for_caltopo_counts(tmp_path):
    """Before: a marker deleted in TAK before it had been written (within 2 seconds, or for as long as CalTopo was
    down) was written anyway, and stayed on CalTopo."""
    ft = _from_tak(tmp_path)

    async def go():
        ft.start()
        try:
            ft.on_cot("main", marker())
            ft.on_cot("main", DELETE_M1)
            await asyncio.sleep(2.5)
        finally:
            await ft.stop()

    asyncio.run(go())
    assert _left_on_caltopo(ft.client.writes) == 0
    assert not ft.items.get("M-1")


def test_a_delete_while_the_item_is_being_written_counts(tmp_path):
    """Before: a delete that came while CalTopo was still answering the write that made the item was ignored."""
    ft = _from_tak(tmp_path)

    async def go():
        ct = ft.client
        ct.gate.clear()
        ft.start()
        try:
            ft.on_cot("main", marker())
            await asyncio.wait_for(ct.started.wait(), 5)       # the write has started; CalTopo hasn't answered
            ft.on_cot("main", DELETE_M1)
            ct.gate.set()
            await asyncio.sleep(2.5)                            # the next round
        finally:
            await ft.stop()

    asyncio.run(go())
    assert _left_on_caltopo(ft.client.writes) == 0
    assert ("DELETE", "/api/v1/map/MAP01/Marker/F1") in ft.client.writes
    assert not ft.items.get("M-1")


def test_a_delete_from_another_tak_group_still_cant_remove_a_waiting_item(tmp_path):
    """The rule from the tenth review still holds: only a connection that feeds the map can delete its items."""
    ft = _from_tak(tmp_path)

    async def go():
        ft.start()
        try:
            ft.on_cot("main", marker())
            ft.on_cot("other", DELETE_M1)
            await asyncio.sleep(2.5)
        finally:
            await ft.stop()

    asyncio.run(go())
    assert _left_on_caltopo(ft.client.writes) == 1


def test_a_position_that_arrives_while_the_last_one_is_sent_is_sent_too():
    """Before: a TAK user's new position that came in while their last one was still on its way to CalTopo was
    counted as sent. If they then stopped, CalTopo kept their older spot for up to a minute."""
    from caltopo_tak_bridge.positions import PositionSender

    from .test_positions import cfg, pli

    s = PositionSender(cfg(every_seconds=2, still_seconds=60, min_move_meters=5))
    sent = []

    async def report(u):
        sent.append(round(u.lat, 4))
        await asyncio.sleep(0.05)                 # CalTopo answering
        if len(sent) == 1:
            s.on_cot("main", pli(lat=36.2))       # the next position arrives meanwhile; then they stop there

    s.report = report

    async def go():
        s.on_cot("main", pli(lat=36.1627))
        s.start()
        try:
            await asyncio.sleep(4.5)
        finally:
            await s.stop()

    asyncio.run(go())
    assert sent[:2] == [36.1627, 36.2]


class CalTopoThatDropsAnAnswer:
    """Stands in for CalTopo. It makes the first new item, but its answer never arrives (a time-out)."""
    signed, closed = True, False

    def __init__(self, drop=1):
        self.features, self.made, self.drop = {}, 0, drop

    async def request(self, method, path, body=None):
        from caltopo_tak_bridge.caltopo import CalTopoError
        parts = path.split("/")                 # '', api, v1, map, <id>, <class>[, <item id>]
        if method == "POST" and len(parts) == 6:
            self.made += 1
            fid = f"F{self.made}"
            # CalTopo keeps a point as it was sent, but with a little rounding.
            geom = dict(body["geometry"])
            if geom["type"] == "Point":
                geom["coordinates"] = [round(x, 7) for x in geom["coordinates"]]
            self.features[fid] = {"type": "Feature", "id": fid, "geometry": geom,
                                  "properties": {**body["properties"], "class": parts[5]}}
            if self.drop:
                self.drop -= 1
                raise CalTopoError("TimeoutError: ")
            return {"id": fid}
        if method == "POST" and len(parts) == 7:
            self.features[parts[6]]["properties"].update(body["properties"])
            self.features[parts[6]]["geometry"] = body["geometry"]
            return {}
        if method == "DELETE":
            self.features.pop(parts[6], None)
            return {}
        return {}

    async def since(self, mid, ts):
        return {"state": {"features": list(self.features.values())}}


def _quick_retry(ft):
    ft.backoff.steps = [0.2]


def test_an_item_whose_write_got_no_answer_isnt_made_twice(tmp_path):
    """Before: when CalTopo made a new item but its answer timed out, the bridge made it again. CalTopo then had
    two, and the first one came back into TAK as a copy that never went away."""
    ft = _from_tak(tmp_path)
    ft.client = CalTopoThatDropsAnAnswer()
    _quick_retry(ft)

    async def go():
        ft.start()
        try:
            ft.on_cot("main", marker())
            await asyncio.sleep(5)
        finally:
            await ft.stop()

    asyncio.run(go())
    assert list(ft.client.features) == ["F1"]
    assert ft.items["M-1"]["MAP01"]["id"] == "F1"
    assert "F1" in ft.made_here("MAP01")          # so it isn't sent back to TAK
    assert not ft.unsure


def test_an_item_whose_write_got_no_answer_is_still_deleted_from_tak(tmp_path):
    """And when it's deleted in TAK before the next try, the item CalTopo made anyway is deleted too."""
    ft = _from_tak(tmp_path)
    ft.client = CalTopoThatDropsAnAnswer()
    _quick_retry(ft)

    async def go():
        ft.start()
        try:
            ft.on_cot("main", marker())
            await asyncio.sleep(2.2)                  # the write got no answer
            ft.on_cot("main", DELETE_M1)
            await asyncio.sleep(2.5)
        finally:
            await ft.stop()

    asyncio.run(go())
    assert ft.client.features == {}
    assert not ft.items.get("M-1") and not ft.unsure


def test_a_different_item_on_the_map_isnt_taken_for_the_lost_one(tmp_path):
    """Only an item with the same kind, name, description and place counts. Anything else: a new one is made."""
    ft = _from_tak(tmp_path)
    ft.client = CalTopoThatDropsAnAnswer()
    _quick_retry(ft)

    async def go():
        ft.start()
        try:
            ft.on_cot("main", marker())
            await asyncio.sleep(2.2)
            ft.client.features["F1"]["geometry"]["coordinates"] = [-86.6, 36.0]    # someone moved it in CalTopo
            await asyncio.sleep(2.5)
        finally:
            await ft.stop()

    asyncio.run(go())
    assert sorted(ft.client.features) == ["F1", "F2"]
    assert ft.items["M-1"]["MAP01"]["id"] == "F2"


def test_the_map_waits_while_a_tak_item_is_being_written_to_it(tmp_path):
    """Before: a read of the map that came back while a TAK item was being written could hold the new item before
    the bridge knew its ID. It went back to TAK as a copy until the next read."""
    import yaml
    from caltopo_tak_bridge.bridge import Bridge, MapWatcher
    from caltopo_tak_bridge.config import load_config

    (tmp_path / "config.yaml").write_text(yaml.safe_dump({
        "tak": {"host": "tak.example.org", "channels": {"main": {}}},
        "defaults": {"tak_items_folder": ""},
        "maps": [{"id": "MAP01", "title": "T", "send_tak_items": True}]}), encoding="utf-8")
    cfg = load_config(tmp_path / "config.yaml")
    b = Bridge(cfg)
    sent = []
    b.send = lambda ch, xml: sent.append(xml)
    w = MapWatcher(b, map_settings(cfg, cfg["maps"][0]))
    feature = {"type": "Feature", "id": "F1", "geometry": {"type": "Point", "coordinates": [-86.5, 36.0]},
               "properties": {"class": "Marker", "title": "Rally point", "description": "From TAK (ALPHA-1)"}}
    w.cache.apply({"timestamp": 1, "state": {"features": [feature]}}, full=True)
    b.fromtak.creating.add("MAP01")              # its write has gone to CalTopo; no answer yet
    w.publish()
    assert not any("F1" in x for x in sent)
    b.fromtak.creating.discard("MAP01")
    b.fromtak.items["M-1"] = {"MAP01": {"id": "F1", "cls": "Marker", "fp": "x"}}     # the answer came
    w.publish()
    assert not any("F1" in x for x in sent)
