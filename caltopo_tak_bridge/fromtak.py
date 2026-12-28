"""Items drawn in TAK to CalTopo: markers, lines and areas, with their edits and deletes.

Writing to a map needs a CalTopo credential (a Team service account, or a credential made for
your own account) and edit rights on the map. The bridge only takes items that a TAK user made:
TAK apps put a link to their own user (relation "p-p") or a <creator> on what they make. Feeds
that share the TAK group, such as aircraft or satellites, carry neither and are left alone.

Each TAK item is remembered with the CalTopo item made from it (from-tak.json beside the
settings), so an edit in TAK updates the same CalTopo item, a delete in TAK deletes it, and
the bridge never sends it back into TAK as a copy.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from . import cot, files, icons
from .backoff import Backoff, GiveUp
from .caltopo import CalTopoError, CalTopoRefused, CalTopoRejected

FOLDER_RECHECK_SECONDS = 15 * 60     # how long the "From TAK" folder's ID is used before it is looked for again

log = logging.getLogger("from-tak")

SKIP_UID_PREFIXES = cot.OWN_UID_PREFIXES


@dataclass
class TakItem:
    uid: str
    cls: str                 # Marker | Shape
    geometry: dict
    properties: dict
    sender: str              # callsign of the TAK user who made it
    points: int = 1          # how many points its geometry has


def _argb_hex(v: str | None) -> str | None:
    try:
        n = int(v) & 0xFFFFFFFF
    except (TypeError, ValueError):
        return None
    return f"{(n >> 16) & 0xFF:02X}{(n >> 8) & 0xFF:02X}{n & 0xFF:02X}"


def _opacity(v: str | None) -> float:
    try:
        return round(((int(v) & 0xFFFFFFFF) >> 24) / 255, 2)
    except (TypeError, ValueError):
        return 0.1


def _stroke_width(v) -> int:
    try:
        w = float(v)
    except (TypeError, ValueError):
        return 2
    return int(min(20, max(1, round(w)))) if w == w and abs(w) != float("inf") else 2


# Limits on what one TAK item can make the bridge write to CalTopo, so a faulty or hostile TAK client
# can't fill a map, or make the bridge hammer CalTopo.
MAX_TITLE = 200
MAX_DESCRIPTION = 4000
MAX_POINTS = 5000
MAX_UID = 200
MAX_WAITING = 1000          # items waiting to be written
MAX_WAITING_POINTS = 200_000   # points in all of them together: 1000 items of MAX_POINTS each would fill the memory
# From one TAK user, so one can't keep everyone else's out. Best effort: the name is the one the TAK client
# gives, so a client that makes names up gets round it, but not round the limits above.
MAX_WAITING_PER_SENDER = 200
MAX_WAITING_POINTS_PER_SENDER = MAX_WAITING_POINTS // 4
MAX_PER_ROUND = 10          # items written per 2-second round (about 5 a second at most)
REFUSED_IN_A_ROW = 5        # this many writes turned down in a row, with none taken, counts as a failure (back off)
MAX_TURNED_DOWN = 5000      # items remembered as turned down, so the same item isn't sent again unchanged
MAX_UNSURE = 1000           # new items CalTopo never answered for, remembered so they aren't made twice
CLOSE_ENOUGH = 1e-5         # degrees (about a meter): how far CalTopo's copy of a point may be from what was sent


def _places(coords, out: list) -> list:
    """Every [longitude, latitude] in a GeoJSON geometry's coordinates, in order (heights and times left out)."""
    if isinstance(coords, list) and coords and isinstance(coords[0], (int, float)) and not isinstance(coords[0], bool):
        two = coords[:2]
        ok = len(two) == 2 and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in two)
        out.append((float(two[0]), float(two[1])) if ok else (float("nan"), float("nan")))
    elif isinstance(coords, list):
        for c in coords:
            _places(c, out)
    return out


def _same_place(geometry, want: dict) -> bool:
    if not isinstance(geometry, dict) or geometry.get("type") != want.get("type"):
        return False
    a, b = _places(geometry.get("coordinates"), []), _places(want.get("coordinates"), [])
    return len(a) == len(b) and all(abs(x[0] - y[0]) <= CLOSE_ENOUGH and abs(x[1] - y[1]) <= CLOSE_ENOUGH
                                    for x, y in zip(a, b))


def made_by_user(det: ET.Element) -> str | None:
    """The callsign (or uid) of the TAK user who made this item, or None when it came from a feed."""
    for link in det.findall("link"):
        if link.get("relation") == "p-p" and link.get("uid"):
            return link.get("parent_callsign") or link.get("uid")
    c = det.find("creator")
    if c is not None and (c.get("uid") or c.get("callsign")):
        return c.get("callsign") or c.get("uid")
    return None


def parse(xml: str) -> TakItem | str | None:
    """A TakItem for a marker or drawing made by a TAK user, the uid (str) of an item TAK deletes,
    or None for anything else."""
    ev = cot.parse(xml)
    if ev is None or ev.tag != "event":
        return None
    typ, uid = ev.get("type", ""), ev.get("uid", "")
    det = ev.find("detail")
    if det is None:
        det = ET.Element("detail")
    if typ == "t-x-d-d":
        link = det.find("link")
        target = link.get("uid") if link is not None else ""
        return target if target and not target.startswith(SKIP_UID_PREFIXES) else None
    if not uid or len(uid) > MAX_UID or uid.startswith(SKIP_UID_PREFIXES) or typ.startswith("t-"):
        return None
    if not (typ.startswith("b-m-p") or typ.startswith("u-d-") or typ.startswith("a-")):
        return None
    if det.find("takv") is not None or det.find("__group") is not None:
        return None                       # a TAK user's own position, not something they drew
    sender = made_by_user(det)
    if sender is None:
        return None
    sender = cot.NAME_CONTROL.sub("", sender)[:80]
    contact = det.find("contact")
    title = ((contact.get("callsign") if contact is not None else "") or "")[:MAX_TITLE]
    rem = det.find("remarks")
    desc = (rem.text or "").strip()[:MAX_DESCRIPTION] if rem is not None else ""
    desc = (desc + "\n" if desc else "") + f"From TAK ({sender})"
    if typ.startswith("u-d-f") or typ.startswith("u-d-r"):
        links = det.findall("link")
        if len(links) > MAX_POINTS:
            return None                   # more points than any real drawing
        pts = []
        for link in links:
            p = link.get("point")
            if not p:
                continue
            try:
                la, lo = (float(x) for x in p.split(",")[:2])
            except ValueError:
                continue
            if -90 <= la <= 90 and -180 <= lo <= 180:
                pts.append([lo, la])
        if len(pts) < 2:
            return None
        stroke = det.find("strokeColor")
        weight = det.find("strokeWeight")
        fill = det.find("fillColor")
        distinct = {tuple(p) for p in pts}
        closed = len(distinct) >= 3 and (typ.startswith("u-d-r") or pts[0] == pts[-1] or fill is not None)
        if len(distinct) < 2:
            return None
        props = {"title": title or "TAK drawing", "description": desc,
                 "stroke": "#" + (_argb_hex(stroke.get("value") if stroke is not None else None) or "FF0000"),
                 "stroke-width": _stroke_width(weight.get("value") if weight is not None else None),
                 "stroke-opacity": 1}
        if closed:
            ring = pts + ([pts[0]] if pts[0] != pts[-1] else [])
            geom = {"type": "Polygon", "coordinates": [ring]}
            props["fill"] = props["stroke"]
            props["fill-opacity"] = _opacity(fill.get("value")) if fill is not None else 0.1
        else:
            geom = {"type": "LineString", "coordinates": pts}
        return TakItem(uid, "Shape", geom, props, sender, len(pts))
    if typ.startswith("u-d-"):
        return None                       # circles, arrows and other drawings: not yet
    pt = ev.find("point")
    if pt is None:
        return None
    try:
        lat, lon = float(pt.get("lat")), float(pt.get("lon"))
    except (TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):      # also catches nan
        return None
    color = det.find("color")
    icon = det.find("usericon")
    symbol, implied = icons.caltopo_marker(icon.get("iconsetpath") if icon is not None else None, typ)
    hexcol = _argb_hex(color.get("argb") if color is not None else None)
    if implied and (symbol != "point" or not hexcol or hexcol == "FFFFFF"):
        hexcol = implied
    props = {"title": title or "TAK marker", "description": desc, "marker-symbol": symbol,
             "marker-color": hexcol or "FF0000", "marker-size": "1"}
    return TakItem(uid, "Marker", {"type": "Point", "coordinates": [lon, lat]}, props, sender)


class FromTak:
    """Takes TAK items from each map's chosen TAK connection and writes them to the map."""

    def __init__(self, cfg: dict, folder: Path):
        self.cfg = cfg
        self.path = folder / "from-tak.json"
        # tak uid -> {map id: {"id": CalTopo feature id, "cls": ..., "fp": ...}}
        self.items: dict[str, dict[str, dict]] = self._load()
        self._save_failing = False
        self.pending: dict[str, tuple[str, TakItem | None]] = {}   # tak uid -> (channel, item or None = delete)
        self.client = None                                          # set by the bridge
        self.maps: list[dict] = []                                  # map settings, set by the bridge
        self.folders: dict[tuple[str, str], str] = {}               # (map id, folder name) -> its CalTopo ID
        self.folder_seen: dict[tuple[str, str], float] = {}         # when each was last found on the map
        self.stats = {"added": 0, "updated": 0, "deleted": 0, "failed": 0}
        self.errors: dict[str, str] = {}                            # map id -> last problem
        self.task: asyncio.Task | None = None
        bc = cfg["backoff"]
        self.backoff = Backoff("to-caltopo-items", bc["steps_seconds"], bc["max_consecutive_failures"])
        self.trouble = False     # CalTopo couldn't be reached on the last round: wait before the next
        self.overflow = 0        # items left out because too many were waiting
        self.turned_down: dict[tuple[str, str], str] = {}   # (tak uid, map id) -> the item CalTopo said no to
        self.refused = 0         # writes turned down in a row
        self.said_unsigned = False   # "no CalTopo credential" was logged: once is enough
        self.writing: dict[str, str] = {}   # tak uid -> its TAK connection, for the items in the round being written
        # (tak uid, map id) -> (class, geometry, properties) of a new item whose write got no answer from CalTopo.
        # CalTopo may have made it anyway, so the next try looks for it on the map before making another.
        self.unsure: dict[tuple[str, str], tuple[str, dict, dict]] = {}
        self.map_now: dict[str, list] = {}       # map id -> its items, read at most once a round to look for those
        self.creating: set[str] = set()          # maps with a new item being written right now

    # --- which CalTopo items came from TAK ----------------------------------------------------

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        # Only entries shaped the way the bridge writes them: a damaged one must not stop every map.
        return {uid: {mid: rec for mid, rec in maps.items()
                      if isinstance(rec, dict) and isinstance(rec.get("id"), str) and isinstance(rec.get("cls"), str)}
                for uid, maps in (data.items() if isinstance(data, dict) else []) if isinstance(maps, dict)}

    def _save(self) -> None:
        try:
            # On the disk before it counts: lost to a power cut, the bridge would make its items on CalTopo again.
            files.save(self.path, json.dumps(self.items, indent=1))
        except OSError as e:
            if not self._save_failing:        # once, not every round while the disk is full
                log.error("could not save %s (%s). It is kept in memory and saved once it can be.", self.path,
                          e.strerror or e)
            self._save_failing = True
            return
        if self._save_failing:
            self._save_failing = False
            log.info("saved %s again", self.path)

    def made_here(self, map_id: str) -> set[str]:
        """CalTopo feature IDs on this map that the bridge made from TAK items (not sent back to TAK)."""
        out = {m[map_id]["id"] for m in self.items.values() if map_id in m}
        out |= {fid for (mid, _), fid in self.folders.items() if mid == map_id and fid}
        return out

    # --- incoming -----------------------------------------------------------------------------

    def targets(self, channel: str) -> list[dict]:
        out = []
        for ms in self.maps:
            if ms["direction"] not in ("both", "send") or not ms.get("send_tak_items"):
                continue
            if (ms.get("tak_items_from") or ms["channel"]) == channel:
                out.append(ms)
        return out

    def on_cot(self, channel: str, xml: str) -> None:
        if not any(self.targets(channel)) and "t-x-d-d" not in xml[:400]:
            return
        got = parse(xml)
        if got is None:
            return
        if isinstance(got, str):
            # Only a delete heard on a connection that feeds that map counts, so someone in another TAK group
            # can't remove items they never saw.
            fed = {ms["id"] for ms in self.targets(channel)}
            if got in self.items and fed & set(self.items[got]):
                self.pending[got] = (channel, None)
            elif self._not_written_yet(got, fed):
                # Still waiting to go to CalTopo, or being written right now. The delete takes its place, or
                # follows it, so the item doesn't stay on CalTopo after it was deleted in TAK.
                self.pending[got] = (channel, None)
            return
        # A change to an item already waiting counts too, in place of the item it replaces: otherwise many small
        # items, each then sent again with thousands of points, got round the limits.
        waiting = [it for uid, (_, it) in self.pending.items() if it is not None and uid != got.uid]
        mine = [it for it in waiting if it.sender == got.sender]
        full = ((got.uid not in self.pending and len(self.pending) >= MAX_WAITING)
                or sum(it.points for it in waiting) + got.points > MAX_WAITING_POINTS)
        if (full or len(mine) >= MAX_WAITING_PER_SENDER
                or sum(it.points for it in mine) + got.points > MAX_WAITING_POINTS_PER_SENDER):
            if not self.overflow:
                log.warning("%d TAK items are already waiting for CalTopo%s; newer ones are left out until they "
                            "are written", len(self.pending), "" if full else f", {len(mine)} of them from {got.sender!r}")
            self.overflow += 1
            return
        self.pending[got.uid] = (channel, got)

    def _not_written_yet(self, uid: str, fed: set[str]) -> bool:
        """An item that is waiting for CalTopo, or in the round being written, and would go to one of these maps."""
        waiting = self.pending.get(uid)
        ch = waiting[0] if waiting else self.writing.get(uid)
        return ch is not None and bool(fed & {ms["id"] for ms in self.targets(ch)})

    # --- writing ------------------------------------------------------------------------------

    def start(self) -> None:
        self.task = asyncio.create_task(self.run(), name="from-tak")

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except (asyncio.CancelledError, Exception):
                pass

    async def run(self) -> None:
        while True:
            await asyncio.sleep(2)
            if self._save_failing:            # a save that failed (a full disk) is tried again each round
                self._save()
            if not self.pending or self.client is None:
                continue
            if not self.client.signed:
                if not self.said_unsigned and any(self.targets(ch) for ch, _ in self.pending.values()):
                    log.warning("items drawn in TAK can't go to CalTopo: no CalTopo credential is saved. Connect your "
                                "CalTopo account on the setup page's CalTopo screen")
                    self.said_unsigned = True
                self.pending.clear()
                continue
            self.said_unsigned = False
            # The bridge drops its CalTopo client when Stop or Restart is pressed. Items still in this round
            # wait for the next one instead of failing halfway.
            client = self.client
            batch, self.pending = self.pending, {}
            changed = False
            self.trouble = False
            waiting = list(batch.items())
            later = waiting[MAX_PER_ROUND:]         # the rest go in the next round, so CalTopo isn't hammered
            waiting = waiting[:MAX_PER_ROUND]
            for wuid, wv in later:
                self.pending.setdefault(wuid, wv)
            self.writing = {wuid: wv[0] for wuid, wv in waiting}
            self.map_now = {}
            if self.overflow and len(self.pending) < MAX_WAITING // 2:
                log.warning("%d TAK items were left out while too many were waiting", self.overflow)
                self.overflow = 0
            why = "CalTopo couldn't be reached"
            while waiting:
                if self.client is not client:
                    for wuid, wv in waiting:
                        self.pending.setdefault(wuid, wv)
                    break
                uid, (channel, item) = waiting.pop(0)
                try:
                    changed |= await self._apply(uid, channel, item, client)
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001
                    log.exception("TAK item %s: unexpected problem", uid)
                if self.refused >= REFUSED_IN_A_ROW:
                    # Everything is being turned down (no edit rights on the map, or CalTopo turning the bridge
                    # away): slow right down instead of writing several items a second that will all be refused.
                    self.refused = 0
                    self.trouble = True
                    why = f"CalTopo turned down {REFUSED_IN_A_ROW} items in a row"
                if self.trouble:
                    # CalTopo can't be reached: don't wait out a time-out for every other item too.
                    # They go back in the queue (a newer copy from TAK wins) and are tried after the back-off.
                    for wuid, wv in waiting:
                        self.pending.setdefault(wuid, wv)
                    break
            self.writing = {}
            if changed:
                self._save()
            if self.trouble and self.client is not client:
                self.trouble = False            # Stop or Restart was pressed: not a CalTopo problem, so no back-off
            if self.trouble:
                try:
                    await self.backoff.fail(why)
                except GiveUp as g:
                    log.error("%s. Items from TAK wait 5 minutes, then the bridge tries again.", g)
                    self.backoff.failures = 0
                    await asyncio.sleep(300)
            else:
                self.backoff.ok()

    async def _apply(self, uid: str, channel: str, item: TakItem | None, client=None) -> bool:
        client = client or self.client
        changed = False
        if item is None:                                    # deleted in TAK
            fed = {ms["id"] for ms in self.targets(channel)}
            for mid in sorted(fed):
                if (uid, mid) not in self.unsure or mid in self.items.get(uid, {}):
                    continue
                # Its write got no answer: CalTopo may have made it anyway. If so, it's deleted below too.
                try:
                    lost = await self._find_lost(uid, mid, client)
                except (CalTopoRefused, CalTopoRejected) as e:
                    self._fail(mid, e)                      # the map can't be read: trying again won't help
                    self.unsure.pop((uid, mid), None)
                    continue
                except CalTopoError as e:
                    if not getattr(client, "closed", False):
                        self._fail(mid, e)
                    self.trouble = True
                    self.pending.setdefault(uid, (channel, None))
                    return changed
                if lost:
                    self.items.setdefault(uid, {})[mid] = {"id": lost, "cls": self.unsure[(uid, mid)][0]}
                    changed = True
                self.unsure.pop((uid, mid), None)
            for mid, rec in list(self.items.get(uid, {}).items()):
                if mid not in fed:
                    continue                    # that map takes its items from another TAK connection
                try:
                    await client.request("DELETE", f"/api/v1/map/{mid}/{rec['cls']}/{rec['id']}")
                    log.info("map %s: deleted %s (deleted in TAK)", mid, rec["id"])
                    self.stats["deleted"] += 1
                except (CalTopoRefused, CalTopoRejected) as e:
                    if "404" not in str(e):
                        self._fail(mid, e)
                        continue
                except CalTopoError as e:
                    if not getattr(client, "closed", False):    # closed: Stop or Restart, not a CalTopo problem
                        self._fail(mid, e)
                    self.trouble = True
                    self.pending.setdefault(uid, (channel, None))
                    break                       # the rest wait for the retry too
                self.items[uid].pop(mid, None)
                changed = True
            if uid in self.items and not self.items[uid]:
                self.items.pop(uid)
            return changed
        # A short fingerprint, not the item itself: from-tak.json keeps one per item, and a drawing can have
        # thousands of points.
        fp = hashlib.sha256(json.dumps([item.cls, item.geometry, item.properties], sort_keys=True).encode()).hexdigest()[:32]
        for ms in self.targets(channel):
            mid = ms["id"]
            rec = self.items.get(uid, {}).get(mid)
            if rec and rec.get("fp") == fp:
                continue                                    # TAK sent it again, unchanged
            if self.turned_down.get((uid, mid)) == fp:
                continue                                    # turned down before, and TAK sent it again unchanged
            props = dict(item.properties)
            try:
                folder = await self._folder(ms, client)
                if folder:
                    props["folderId"] = folder
                if rec and rec.get("cls") != item.cls:
                    rec = None          # a marker became a shape in TAK (or the other way): make a new item
                if not rec and (uid, mid) in self.unsure:
                    lost = await self._find_lost(uid, mid, client)
                    if lost:
                        log.info("map %s: %r was made on CalTopo by an earlier try that got no answer; using that one",
                                 mid, props["title"])
                        rec = self.items.setdefault(uid, {})[mid] = {"id": lost, "cls": item.cls}
                        changed = True
                if rec:
                    body = {"type": "Feature", "id": rec["id"], "geometry": item.geometry, "properties": props}
                    try:
                        await client.request("POST", f"/api/v1/map/{mid}/{item.cls}/{rec['id']}", body)
                    except CalTopoRefused as e:
                        if "404" not in str(e):
                            raise
                        log.info("map %s: %r was deleted in CalTopo; adding it again", mid, props["title"])
                        rec = None
                if rec:
                    rec["fp"] = fp
                    self.stats["updated"] += 1
                    log.info("map %s: updated %r from TAK (%s)", mid, props["title"], item.sender)
                else:
                    body = {"type": "Feature", "geometry": item.geometry, "properties": props}
                    self.creating.add(mid)
                    try:
                        res = await client.request("POST", f"/api/v1/map/{mid}/{item.cls}", body)
                        fid = res.get("id") if isinstance(res, dict) else None
                        if not isinstance(fid, str) or not fid:
                            raise CalTopoError(f"CalTopo didn't say what ID it gave the new item: {str(res)[:120]}")
                    except (CalTopoRefused, CalTopoRejected):
                        raise                   # CalTopo answered no: nothing was made
                    except CalTopoError:
                        if len(self.unsure) >= MAX_UNSURE:
                            self.unsure.clear()
                        self.unsure[(uid, mid)] = (item.cls, item.geometry, dict(props))
                        raise
                    finally:
                        self.creating.discard(mid)
                    self.items.setdefault(uid, {})[mid] = {"id": fid, "cls": item.cls, "fp": fp}
                    self.stats["added"] += 1
                    log.info("map %s: added %r from TAK (%s)", mid, props["title"], item.sender)
                self.errors.pop(mid, None)
                self.turned_down.pop((uid, mid), None)
                self.unsure.pop((uid, mid), None)
                self.refused = 0
                changed = True
            except (CalTopoRefused, CalTopoRejected) as e:
                self._fail(mid, e)                              # not retried: it would fail the same way
                if len(self.turned_down) >= MAX_TURNED_DOWN:
                    self.turned_down.clear()
                self.turned_down[(uid, mid)] = fp
                self.refused += 1
            except CalTopoError as e:
                if not getattr(client, "closed", False):
                    self._fail(mid, e)
                self.trouble = True
                self.pending.setdefault(uid, (channel, item))   # try again after the back-off
                break                                           # maps already done are skipped then (same fp)
        return changed

    async def _find_lost(self, uid: str, mid: str, client) -> str | None:
        """The CalTopo ID of a new item whose write got no answer, if CalTopo made it anyway: an item on the map
        that the bridge doesn't know, with the same kind, name, description and place as what was sent."""
        cls, geometry, props = self.unsure[(uid, mid)]
        if mid not in self.map_now:
            res = await client.since(mid, 0)
            state = res.get("state") if isinstance(res, dict) else None
            feats = state.get("features") if isinstance(state, dict) else None
            self.map_now[mid] = feats if isinstance(feats, list) else []
        known = self.made_here(mid)
        for f in self.map_now[mid]:
            if not isinstance(f, dict) or not isinstance(f.get("id"), str) or not f["id"] or f["id"] in known:
                continue
            p = f.get("properties") if isinstance(f.get("properties"), dict) else {}
            if (p.get("class") == cls and p.get("title") == props.get("title")
                    and p.get("description") == props.get("description") and _same_place(f.get("geometry"), geometry)):
                return f["id"]
        return None

    async def _folder(self, ms: dict, client=None) -> str:
        client = client or self.client
        name = str(ms.get("tak_items_folder") or "").strip()
        if not name:
            return ""
        mid = ms["id"]
        # By map and name: when the folder's name is changed on the Maps screen, items go to the new one.
        at = (mid, name.lower())
        # Looked for again now and then: a folder deleted in CalTopo is made again instead of being used
        # until the bridge restarts.
        if self.folders.get(at) and time.monotonic() - self.folder_seen.get(at, 0) < FOLDER_RECHECK_SECONDS:
            return self.folders[at]
        res = await client.since(mid, 0)
        state = res.get("state") if isinstance(res, dict) else None
        feats = state.get("features") if isinstance(state, dict) else None
        for f in feats if isinstance(feats, list) else []:
            p = (f.get("properties") or {}) if isinstance(f, dict) else {}
            if (isinstance(p, dict) and p.get("class") == "Folder" and isinstance(f.get("id"), str)
                    and str(p.get("title", "")).strip().lower() == name.lower()):
                self.folders[at], self.folder_seen[at] = f["id"], time.monotonic()
                return f["id"]
        made = await client.request("POST", f"/api/v1/map/{mid}/Folder",
                                    {"type": "Feature", "properties": {"title": name}})
        fid = made.get("id") if isinstance(made, dict) else None
        if not isinstance(fid, str) or not fid:
            # Not kept: the next item looks for the folder (or makes it) again.
            log.warning("map %s: CalTopo's answer to making the folder %r held no ID; the item goes outside it", mid, name)
            return ""
        self.folders[at], self.folder_seen[at] = fid, time.monotonic()
        log.info("map %s: made the folder %r for items from TAK", mid, name)
        return fid

    def _fail(self, mid: str, e: Exception) -> None:
        self.stats["failed"] += 1
        msg = str(e)
        if isinstance(e, CalTopoRefused):
            msg += " Check that your CalTopo account can edit this map."
        self.errors[mid] = msg
        log.error("map %s: couldn't write an item from TAK: %s", mid, msg)

    def status(self) -> dict:
        return {"stats": dict(self.stats), "errors": dict(self.errors), "tracked": len(self.items),
                "time": time.time()}
