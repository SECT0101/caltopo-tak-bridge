from caltopo_tak_bridge.caltopo import MapCache


def feat(fid, cls="Marker", **p):
    return {"id": fid, "type": "Feature", "geometry": {"type": "Point", "coordinates": [-86.7, 36.1]},
            "properties": {"class": cls, "title": fid, **p}}


def test_full_then_changes_then_delete():
    c = MapCache("M")
    changed, deleted = c.apply({"timestamp": 10, "state": {"features": [feat("a"), feat("b")]},
                                "ids": {"Marker": ["a", "b"]}}, full=True)
    assert changed == {"Marker/a", "Marker/b"} and not deleted and c.timestamp == 10
    changed, deleted = c.apply({"timestamp": 20, "state": {"features": [feat("a", description="new")]}})
    assert changed == {"Marker/a"} and c.features["Marker/a"]["properties"]["description"] == "new"
    changed, deleted = c.apply({"timestamp": 30, "state": {"features": []}, "ids": {"Marker": ["a"]}})
    assert deleted == {"Marker/b"} and set(c.features) == {"Marker/a"}


def test_geometry_only_change_keeps_properties():
    c = MapCache("M")
    c.apply({"state": {"features": [feat("a", description="keep")]}}, full=True)
    c.apply({"state": {"features": [{"id": "a", "geometry": {"type": "Point", "coordinates": [-86.0, 36.0]},
                                     "properties": {"class": "Marker", "nop": True}}]}})
    f = c.features["Marker/a"]
    assert f["properties"]["description"] == "keep" and f["geometry"]["coordinates"] == [-86.0, 36.0]


def test_incremental_live_track_points_are_added_once():
    c = MapCache("M")
    g0 = {"type": "LineString", "incremental": True, "coordinates": [[-86.7, 36.1, 0, 1000], [-86.7, 36.2, 0, 2000]]}
    c.apply({"state": {"features": [{"id": "t", "geometry": g0, "properties": {"class": "LiveTrack", "title": "T"}}]}}, full=True)
    g1 = {"type": "LineString", "incremental": True, "coordinates": [[-86.7, 36.2, 0, 2000], [-86.7, 36.3, 0, 3000]]}
    c.apply({"state": {"features": [{"id": "t", "geometry": g1, "properties": {"class": "LiveTrack"}}]}})
    assert [p[3] for p in c.features["LiveTrack/t"]["geometry"]["coordinates"]] == [1000, 2000, 3000]


def test_full_refresh_notices_deletes_without_ids():
    c = MapCache("M")
    c.apply({"state": {"features": [feat("a"), feat("b")]}}, full=True)
    _, deleted = c.apply({"state": {"features": [feat("a")]}}, full=True)
    assert deleted == {"Marker/b"}
