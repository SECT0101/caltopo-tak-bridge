"""Two made-up CalTopo maps near Nashville, used by the tests and the stand-in CalTopo."""
from __future__ import annotations

import json
import sys
import time


def _f(fid, cls, geom, **props):
    props["class"] = cls
    props.setdefault("title", "")
    props.setdefault("updated", int(time.time() * 1000))
    return {"type": "Feature", "id": fid, "geometry": geom, "properties": props}


def _pt(lat, lon):
    return {"type": "Point", "coordinates": [lon, lat]}


def _track(points, start_ms, step_s=60):
    return {"type": "LineString", "coordinates": [[lon, lat, 150, start_ms + i * step_s * 1000]
                                                  for i, (lat, lon) in enumerate(points)]}


def maps(now_ms: int | None = None) -> dict:
    now = now_ms or int(time.time() * 1000)
    walk = [(36.1600 + i * 0.0005, -86.7800 + i * 0.0004) for i in range(40)]   # 40 minutes of walking
    old = now - 6 * 3600 * 1000
    m1 = [
        {"type": "Feature", "id": "FLD-LIVE", "geometry": None, "properties": {"class": "Folder", "title": "Live Tracks"}},
        {"type": "Feature", "id": "FLD-HAZ", "geometry": None, "properties": {"class": "Folder", "title": "Hazards"}},
        {"type": "Feature", "id": "OP1", "geometry": None, "properties": {"class": "OperationalPeriod", "title": "OP 1 Day"}},
        _f("M-HELI", "Marker", _pt(36.165, -86.784), title="LZ North", **{"marker-symbol": "airops-helibase", "marker-color": "FF0000"}),
        _f("M-ROAD", "Marker", _pt(36.162, -86.781), title="Road closed at bridge", folderId="FLD-HAZ",
           **{"marker-symbol": "point", "marker-color": "FFA500"}, description="Washed out"),
        _f("M-DOT", "Marker", _pt(36.161, -86.782), title="Spot", **{"marker-symbol": "point", "marker-color": "00FF00"}),
        _f("M-SMS", "Marker", _pt(36.163, -86.786), title="subject1 6155551234", **{"marker-symbol": "point"}),
        _f("L-ROUTE", "Shape", {"type": "LineString", "coordinates": [[-86.79, 36.16], [-86.78, 36.17], [-86.77, 36.175]]},
           title="Access road", stroke="#0000FF", **{"stroke-width": 4}),
        _f("T-OLD", "Shape", _track(walk[:10], old), title="Yesterday's track", stroke="#AA00AA"),
        _f("A-AREA", "Shape", {"type": "Polygon", "coordinates": [[[-86.80, 36.15], [-86.79, 36.15], [-86.79, 36.16],
                                                                    [-86.80, 36.16], [-86.80, 36.15]]]},
           title="Search boundary", stroke="#FF0000", fill="#FF0000", **{"fill-opacity": 0.1}),
        _f("AS-12", "Assignment", {"type": "Polygon", "coordinates": [[[-86.785, 36.155], [-86.78, 36.155], [-86.78, 36.16],
                                                                       [-86.785, 36.155]]]},
           title="", letter="A", number="12", status="INPROGRESS", resourceType="GROUND", teamSize=4, priority="HIGH",
           responsivePOD="HIGH", operationalPeriodId="OP1", primaryFrequency="155.160", description="Grid search"),
        _f("AS-13", "Assignment", {"type": "LineString", "coordinates": [[-86.77, 36.15], [-86.76, 36.155]]},
           title="B 13", status="DRAFT", resourceType="DOG"),
        _f("C-1", "Clue", _pt(36.158, -86.783), title="Clue 1: glove", description="Left hand, blue"),
        _f("LT-1", "LiveTrack", _track(walk, now - 39 * 60 * 1000), title="Team 3 (J Smith)", stroke="#00AAFF"),
        _f("LT-OFF", "LiveTrack", _track(walk[:5], old), title="Gone home"),
        _f("LF-1", "Shape", _track(walk[:20], now - 19 * 60 * 1000), title="K9 Rex", folderId="FLD-LIVE"),
    ]
    m2 = [
        _f("X-1", "Marker", _pt(35.96, -83.92), title="Staging area", **{"marker-symbol": "logs-staging"}),
    ]
    return {"MAP01": {"title": "Training search", "features": m1}, "MAP02": {"title": "Knoxville exercise", "features": m2}}


if __name__ == "__main__":
    json.dump(maps(), open(sys.argv[1], "w"), indent=1) if len(sys.argv) > 1 else print(json.dumps(maps(), indent=1))
