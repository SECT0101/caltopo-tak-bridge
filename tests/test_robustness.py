"""Odd data from CalTopo or TAK must never stop the bridge or produce broken TAK messages."""
import copy
import json
import random
import re
import xml.etree.ElementTree as ET

from caltopo_tak_bridge import cot, fromtak, positions
from caltopo_tak_bridge.caltopo import MapCache
from caltopo_tak_bridge.config import DEFAULTS, map_settings, merge
from caltopo_tak_bridge.mapping import Mapper

from .sample_maps import maps

WEIRD = [None, "", 0, -1, 1e308, float("nan"), float("inf"), "x" * 500, [], {}, [None], [[]], "\x00\x0b", True,
         "<b>&", [1], [1, 2, 3, 4, 5, 6], {"a": 1}, -999.0, "12", [["a", "b"]]]


def mutate(o, rnd):
    if isinstance(o, dict):
        o = dict(o)
        for k in list(o):
            r = rnd.random()
            if r < 0.15:
                o[k] = rnd.choice(WEIRD)
            elif r < 0.2:
                o.pop(k)
            else:
                o[k] = mutate(o[k], rnd)
        return o
    if isinstance(o, list):
        o = [mutate(x, rnd) for x in o]
        if o and rnd.random() < 0.1:
            o.pop(rnd.randrange(len(o)))
        return o
    return rnd.choice(WEIRD) if rnd.random() < 0.05 else o


def test_odd_caltopo_data_never_stops_a_map_or_breaks_a_message():
    rnd = random.Random(1)
    cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}}})
    cfg["maps"] = [{"id": "MAP01", "title": "T", "show": {"live_tracks": True, "finished_tracks": True}}]
    ms = map_settings(cfg, cfg["maps"][0])
    base = maps()["MAP01"]["features"]
    for _ in range(400):
        c = MapCache("MAP01")
        c.apply({"timestamp": 1, "state": {"features": copy.deepcopy(base)}}, full=True)
        c.apply(mutate({"timestamp": 5, "state": {"features": copy.deepcopy(base)}, "ids": {"Marker": ["M-HELI"]}}, rnd),
                full=rnd.random() < 0.5)
        for it in Mapper(cfg, ms).items(c).values():
            ET.fromstring(it.xml)
            assert not re.search(r'(lat|lon|point|value)="[^"]*(nan|inf)', it.xml, re.I)


def test_junk_from_tak_never_crashes_the_readers():
    rnd = random.Random(3)
    good = [
        b'<event version="2.0" uid="A" type="a-f-G-U-C" how="m-g"><point lat="36" lon="-86" hae="0" ce="1" le="1"/>'
        b'<detail><contact callsign="X"/><__group name="Cyan"/><takv/></detail></event>',
        b'<event version="2.0" uid="M" type="b-m-p-s-m" how="h-g-i-g-o"><point lat="36" lon="-86" hae="0" ce="1" le="1"/>'
        b'<detail><contact callsign="X"/><link uid="A" relation="p-p"/><color argb="-65536"/></detail></event>',
        b'<event version="2.0" uid="D" type="u-d-f" how="h-e"><point lat="36" lon="-86" hae="0" ce="1" le="1"/><detail>'
        b'<contact callsign="A"/><link point="36,-86"/><link point="36.1,-86"/><strokeWeight value="3"/><creator uid="u"/>'
        b'</detail></event>',
    ]
    for _ in range(3000):
        b = bytearray(rnd.choice(good))
        for _ in range(rnd.randint(1, 6)):
            pos = rnd.randrange(len(b))
            r = rnd.random()
            if r < 0.4:
                b[pos] = rnd.randrange(256)
            elif r < 0.7:
                del b[pos:pos + rnd.randint(1, 20)]
            else:
                b[pos:pos] = bytes(rnd.randrange(256) for _ in range(rnd.randint(1, 10)))
        for x in cot.StreamSplitter().feed(bytes(b)) + [bytes(b).decode("utf-8", "replace")]:
            positions.parse_pli(x)
            r = fromtak.parse(x)
            if isinstance(r, fromtak.TakItem):
                json.dumps([r.geometry, r.properties], allow_nan=False)


def test_messages_with_a_doctype_are_not_expanded():
    bomb = ('<!DOCTYPE l [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]>'
            '<event version="2.0" uid="A" type="b-m-p-s-m"><point lat="36" lon="-86"/><detail>'
            '<contact callsign="&b;"/><link uid="A" relation="p-p"/></detail></event>')
    # the splitter starts each message at <event, so a DOCTYPE before it is never parsed
    for x in cot.StreamSplitter().feed(bomb.encode()):
        assert fromtak.parse(x) is None and positions.parse_pli(x) is None
