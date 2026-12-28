"""Turning CalTopo map items into TAK items, with each map's filters applied.

Every CalTopo item has a permanent ID, so TAK IDs are stable: CalTopo-<map>-<item>, plus
-trail for a live track's trail. The same item always replaces itself in TAK.
"""
from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass

from .positions import is_ours
from . import cot, icons

LIVE_CLASSES = ("LiveTrack", "AppTrack")
SKIP_CLASSES = ("Folder", "OperationalPeriod", "CollaborativeMap", "UserFolder", "MapMediaObject", "Comment")
SMS_LOCATOR = re.compile(r"^subject\d*\s+(\d{10,})$", re.I)
LIVE_TYPE = "a-f-G-U-C"
STATUS_WORDS = {"DRAFT": "Draft", "PREPARED": "Prepared", "INPROGRESS": "In progress", "COMPLETED": "Completed"}
MAX_POINTS = 5000      # points in one TAK line or area; a longer recorded track is thinned evenly to this


@dataclass
class Item:
    uid: str
    xml: str
    channel: str
    kind: str          # markers, lines, areas, assignments, clues, live_tracks, finished_tracks
    feature: str       # "<class>/<id>" in the map copy


class Mover:
    """Remembers when each live track last moved, for tracks whose points carry no times."""

    def __init__(self):
        self.seen: dict[str, tuple[str, float]] = {}

    def last_moved(self, key: str, last_point: list) -> float | None:
        t = _time(last_point)
        # A time dated ahead of now is a wrong clock: it would keep the track live forever, so it is
        # treated as no time at all and the track counts as moving only when its position changes.
        if t > 1e11 and t / 1000.0 <= time.time() + 300:
            return t / 1000.0
        where = f"{last_point[0]:.6f},{last_point[1]:.6f}"
        prev = self.seen.get(key)
        if prev is None:
            self.seen[key] = (where, 0.0)    # first look: unknown, so not live until it moves
            return None
        if prev[0] != where:
            self.seen[key] = (where, time.time())
            return time.time()
        return prev[1] or None


def _ll(c) -> tuple[float, float] | None:
    try:
        lon, lat = float(c[0]), float(c[1])
    except (TypeError, ValueError, IndexError, KeyError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lon)) or abs(lat) > 90 or abs(lon) > 180 or (abs(lat) < 0.01 and abs(lon) < 0.01):
        return None
    return lat, lon


def _time(c) -> float:
    """The time (ms) on a track point, or 0 when it has none or something odd."""
    t = c[3] if isinstance(c, list) and len(c) > 3 else 0
    return float(t) if isinstance(t, (int, float)) and not isinstance(t, bool) and math.isfinite(t) else 0.0


def _number(v) -> float:
    """A number from CalTopo, or 0 for anything odd (text, true/false, infinity)."""
    try:
        n = float(v) if not isinstance(v, bool) else 0.0
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return n if math.isfinite(n) else 0.0


def _has_times(coords: list) -> bool:
    return bool(coords) and _time(coords[-1]) > 1e11


def _width(v, default: float = 3.0) -> float:
    try:
        w = float(v)
    except (TypeError, ValueError):
        return default
    return min(20.0, max(0.5, w)) if math.isfinite(w) else default


_reported: dict[tuple[str, str], str] = {}


def _report_once(map_id: str, key: str, e: Exception) -> None:
    """Log an item that can't be turned into a TAK message in full once, not on every check of the map."""
    import logging
    log = logging.getLogger("mapping")
    if _reported.get((map_id, key)) == repr(e):
        return
    if len(_reported) > 5000:
        _reported.clear()
    _reported[(map_id, key)] = repr(e)
    log.warning("map %s: left out %s, which CalTopo sent in a shape the bridge can't use (%s: %s)",
                map_id, key, type(e).__name__, e)
    log.debug("details", exc_info=e)


def _thin(pts: list, most: int = MAX_POINTS) -> list:
    """At most `most` points, evenly spread, always keeping the first and last. A track with tens of
    thousands of points would make a TAK message of megabytes, which TAK Server or the phones may refuse."""
    if len(pts) <= most:
        return pts
    step = (len(pts) - 1) / (most - 1)
    return [pts[round(i * step)] for i in range(most)]


def _join(*parts) -> str:
    return "\n".join(str(p) for p in parts if p not in (None, "", 0))


class Mapper:
    def __init__(self, cfg: dict, ms: dict, mover: Mover | None = None):
        self.cfg = cfg
        self.ms = ms
        self.map_id = ms["id"]
        self.mover = mover or Mover()
        # Items are sent again only when a map is checked, at most every resend_seconds, and a check can wait up
        # to timeout_seconds for CalTopo. TAK must keep them at least twice that long, or they blink out between sends.
        cc = cfg["caltopo"]
        floor = 2 * int(max(float(cfg["tak"]["resend_seconds"]), float(cc["update_seconds"]))
                        + float(cc.get("timeout_seconds") or 0))
        self.stale = max(int(float(cfg["tak"]["stale_minutes"]) * 60), floor)
        self.track_stale = max(int(float(cfg["tak"]["track_stale_minutes"]) * 60), floor)
        self.channel = ms["channel"]
        self.tracks_channel = ms["tracks_channel"] or ms["channel"]
        self.only = {s.strip().lower() for s in ms["folders_only"] if str(s).strip()}
        self.skip = {s.strip().lower() for s in ms["folders_skip"] if str(s).strip()}
        self.live_names = {s.strip().lower() for s in ms["live_track_names"] if str(s).strip()}
        self.live_folder = str(ms["live_track_folder"] or "").strip().lower()
        self.prefix = ms.get("label_prefix") or ""
        self.caltopo_icons = bool(cfg["tak"].get("caltopo_icons", True))
        self.team = str(ms.get("live_track_team") or "").strip()
        self.own_key = str((cfg.get("to_caltopo") or {}).get("connect_key") or "")
        self.made_from_tak: set[str] = set()   # CalTopo items the bridge made from TAK items: never sent back

    def uid(self, fid: str, suffix: str = "") -> str:
        return f"CalTopo-{self.map_id}-{fid}{suffix}"

    def _shown(self, kind: str) -> bool:
        return bool(self.ms["show"].get(kind))

    def items(self, cache, now: float | None = None) -> dict[str, Item]:
        now = now or time.time()
        folders = {k: v.lower() for k, v in cache.folders().items()}
        ops = cache.operational_periods()
        out: dict[str, Item] = {}
        for key, f in cache.features.items():
            try:
                for it in self.feature(key, f, folders, ops, now):
                    out[it.uid] = it
            except Exception as e:  # noqa: BLE001 - one odd item must not stop the rest of the map
                _report_once(self.map_id, key, e)
        return out

    # ------------------------------------------------------------------------------------

    def feature(self, key: str, f: dict, folders: dict, ops: dict, now: float) -> list[Item]:
        p = f.get("properties") or {}
        g = f.get("geometry") or {}
        cls = p.get("class") or ""
        if cls in SKIP_CLASSES or not g or f.get("id") in self.made_from_tak:
            return []
        if cls in LIVE_CLASSES and is_ours(p.get("deviceId", ""), self.own_key):
            return []   # a TAK user the bridge reports to CalTopo: they are already on TAK
        folder = folders.get(p.get("folderId") or "", "")
        if self.only and folder not in self.only:
            return []
        if folder and folder in self.skip:
            return []
        title = str(p.get("title") or "").strip()
        in_live_folder = bool(self.live_folder and self.live_folder in folder)
        live = cls in LIVE_CLASSES or in_live_folder or (title.lower() in self.live_names and bool(title))
        max_age = float(self.ms.get("max_age_hours") or 0)
        updated = _number(p.get("updated"))
        if max_age and not live and updated and now - updated / 1000.0 > max_age * 3600:
            return []
        gtype = g.get("type")
        if gtype == "Point":
            return self._point(key, f, p, g, cls, title, live)
        if gtype in ("LineString", "MultiLineString"):
            return self._line(key, f, p, g, cls, title, live, ops, now)
        if gtype in ("Polygon", "MultiPolygon"):
            return self._area(key, f, p, g, cls, title, ops)
        return []

    # --- points ---------------------------------------------------------------------------

    def _point(self, key, f, p, g, cls, title, live) -> list[Item]:
        ll = _ll(g.get("coordinates") or [])
        if not ll:
            return []
        lat, lon = ll
        desc = str(p.get("description") or "").strip()
        color_hex = str(p.get("marker-color") or "").lstrip("#")[:6] or None
        argb = cot.css_to_argb("#" + color_hex) if color_hex else None
        if cls == "Clue":
            if not self._shown("clues"):
                return []
            name = title or "Clue"
            xml = cot.point(uid=self.uid(f["id"]), cot_type="a-f-G", lat=lat, lon=lon,
                            callsign=self.prefix + name, remarks=_join("Clue", desc, self._found(p)),
                            iconsetpath=icons.clue_icon(), argb=argb, stale_seconds=self.stale,
                            map_id=self.map_id, feature_id=f["id"])
            return [Item(self.uid(f["id"]), xml, self.channel, "clues", key)]
        if live:
            if not self._shown("live_tracks"):
                return []
            name = title or "Live track"
            xml = cot.point(uid=self.uid(f["id"]), cot_type=LIVE_TYPE, lat=lat, lon=lon, callsign=self.prefix + name,
                            remarks=_join("Live track", desc), argb=argb, stale_seconds=self.track_stale,
                            map_id=self.map_id, feature_id=f["id"], team=self.team, how="m-g")
            return [Item(self.uid(f["id"]), xml, self.tracks_channel, "live_tracks", key)]
        if not self._shown("markers"):
            return []
        name = title or "Marker"
        symbol = p.get("marker-symbol") or "point"
        phone = ""
        label = ""
        m = SMS_LOCATOR.match(name)
        if m:
            phone, label, argb = "+1" + m.group(1), "SMS locator", cot.css_to_argb("#FF00FF")
        path = icons.resolve(symbol, f"{name} {desc}", caltopo_set=self.caltopo_icons, color=color_hex)
        cot_type = "a-f-G" if path else "b-m-p-s-m"
        if m:
            cot_type = LIVE_TYPE
        xml = cot.point(uid=self.uid(f["id"]), cot_type=cot_type, lat=lat, lon=lon, callsign=self.prefix + name,
                        remarks=_join(label, desc), argb=argb, iconsetpath=path, stale_seconds=self.stale,
                        map_id=self.map_id, feature_id=f["id"], phone=phone)
        return [Item(self.uid(f["id"]), xml, self.channel, "markers", key)]

    @staticmethod
    def _found(p: dict) -> str:
        for k in ("found", "foundBy", "time"):
            if p.get(k):
                return f"{k[0].upper()}{k[1:]}: {p[k]}"
        return ""

    # --- lines and tracks -------------------------------------------------------------------

    def _line(self, key, f, p, g, cls, title, live, ops, now) -> list[Item]:
        coords = g.get("coordinates") if isinstance(g.get("coordinates"), list) else []
        if g.get("type") == "MultiLineString":
            coords = [c for part in coords if isinstance(part, list) for c in part]
        coords = [c for c in coords if _ll(c)]
        if len(coords) < 1:
            return []
        stroke = cot.css_to_argb(p.get("stroke") or "#FF0000", p.get("stroke-opacity", 1))
        weight = _width(p.get("stroke-width"))
        desc = str(p.get("description") or "").strip()
        if cls == "Assignment":
            return self._assignment(key, f, p, [_ll(c) for c in coords], False, ops)
        if live:
            return self._live(key, f, p, coords, title, stroke, weight, now)
        kind = "finished_tracks" if _has_times(coords) else "lines"
        if not self._shown(kind) or len(coords) < 2:
            return []
        name = title or ("Track" if kind == "finished_tracks" else "Line")
        xml = cot.shape(uid=self.uid(f["id"]), points=_thin([_ll(c) for c in coords]), closed=False, callsign=self.prefix + name,
                        remarks=_join("Recorded track" if kind == "finished_tracks" else "", desc),
                        stroke=stroke, weight=weight, stale_seconds=self.stale, map_id=self.map_id, feature_id=f["id"])
        return [Item(self.uid(f["id"]), xml, self.channel, kind, key)]

    def _live(self, key, f, p, coords, title, stroke, weight, now) -> list[Item]:
        if not self._shown("live_tracks"):
            return []
        moved = self.mover.last_moved(key, coords[-1])
        if moved is None or now - moved > float(self.ms["live_minutes"]) * 60:
            return []      # not reporting: leave it off TAK (the finished-tracks switch covers old tracks)
        name = title or "Live track"
        lat, lon = _ll(coords[-1])
        out = [Item(self.uid(f["id"]),
                    cot.point(uid=self.uid(f["id"]), cot_type=LIVE_TYPE, lat=lat, lon=lon, callsign=self.prefix + name,
                              remarks=_join("Live track", str(p.get("description") or "").strip()),
                              stale_seconds=self.track_stale, map_id=self.map_id, feature_id=f["id"],
                              team=self.team, how="m-g"),
                    self.tracks_channel, "live_tracks", key)]
        display = self.ms["track_display"]
        if display == "position":
            return out
        trail = coords
        if display == "trail":
            if _has_times(coords):
                cut = (now - float(self.ms["trail_minutes"]) * 60) * 1000
                trail = [c for c in coords if _time(c) >= cut]
            else:
                trail = coords[-60:]
        if len(trail) >= 2:
            uid = self.uid(f["id"], "-trail")
            out.append(Item(uid, cot.shape(uid=uid, points=_thin([_ll(c) for c in trail]), closed=False,
                                           callsign=self.prefix + name + " trail", stroke=stroke, weight=weight,
                                           stale_seconds=self.track_stale, map_id=self.map_id, feature_id=f["id"]),
                            self.tracks_channel, "live_tracks", key))
        return out

    # --- areas and assignments -----------------------------------------------------------------

    def _area(self, key, f, p, g, cls, title, ops) -> list[Item]:
        rings = g.get("coordinates") if isinstance(g.get("coordinates"), list) else []
        ring = (rings[0][0] if g.get("type") == "MultiPolygon" and rings and isinstance(rings[0], list) and rings[0]
                else rings[0] if rings else [])
        pts = _thin([_ll(c) for c in ring if _ll(c)] if isinstance(ring, list) else [])
        if len(pts) < 3:
            return []
        if cls == "Assignment":
            return self._assignment(key, f, p, pts, True, ops)
        if not self._shown("areas"):
            return []
        stroke = cot.css_to_argb(p.get("stroke") or "#FF0000", p.get("stroke-opacity", 1))
        fill = cot.css_to_argb(p.get("fill") or p.get("stroke") or "#FF0000",
                               p.get("fill-opacity") if p.get("fill-opacity") is not None else 0.1)
        xml = cot.shape(uid=self.uid(f["id"]), points=pts, closed=True, callsign=self.prefix + (title or "Area"),
                        remarks=str(p.get("description") or "").strip(), stroke=stroke,
                        weight=_width(p.get("stroke-width")), fill=fill, stale_seconds=self.stale,
                        map_id=self.map_id, feature_id=f["id"])
        return [Item(self.uid(f["id"]), xml, self.channel, "areas", key)]

    def _assignment(self, key, f, p, pts, closed, ops) -> list[Item]:
        if not self._shown("assignments"):
            return []
        pts = _thin([q for q in pts if q])
        if len(pts) < (3 if closed else 2):
            return []
        status = str(p.get("status") or "").upper()
        name = str(p.get("title") or "").strip() or " ".join(
            str(x) for x in (p.get("letter"), p.get("number")) if x) or "Assignment"
        color = (self.ms["assignment_colors"] or {}).get(status) or p.get("stroke") or "#FF6D00"
        stroke = cot.css_to_argb(color, 1)
        fill = cot.css_to_argb(color, 0.15)
        team = " ".join(str(x) for x in (p.get("resourceType"), f"x{p['teamSize']}" if p.get("teamSize") else "") if x)
        remarks = _join(
            f"Assignment {name}" + (f" ({STATUS_WORDS.get(status, status.title())})" if status else ""),
            f"Operational period: {ops[p['operationalPeriodId']]}" if p.get("operationalPeriodId") in ops else "",
            f"Team: {team}" if team else "",
            f"Priority: {str(p['priority']).title()}" if p.get("priority") else "",
            "POD responsive/unresponsive/clue: " + "/".join(str(p.get(k) or "-").title() for k in ("responsivePOD", "unresponsivePOD", "cluePOD"))
            if any(p.get(k) for k in ("responsivePOD", "unresponsivePOD", "cluePOD")) else "",
            f"Frequencies: {', '.join(str(x) for x in (p.get('primaryFrequency'), p.get('secondaryFrequency')) if x)}"
            if p.get("primaryFrequency") or p.get("secondaryFrequency") else "",
            f"Time allocated: {p['timeAllocated']}" if p.get("timeAllocated") else "",
            f"Transportation: {p['transportation']}" if p.get("transportation") else "",
            str(p.get("description") or "").strip(),
            f"Previous efforts: {p['previousEfforts']}" if p.get("previousEfforts") else "",
        )
        label = name + (f" - {STATUS_WORDS.get(status, status.title())}" if status else "")
        xml = cot.shape(uid=self.uid(f["id"]), points=pts, closed=closed, callsign=self.prefix + label, remarks=remarks,
                        stroke=stroke, weight=4.0, fill=fill if closed else None, labels=True,
                        stale_seconds=self.stale, map_id=self.map_id, feature_id=f["id"])
        return [Item(self.uid(f["id"]), xml, self.channel, "assignments", key)]
