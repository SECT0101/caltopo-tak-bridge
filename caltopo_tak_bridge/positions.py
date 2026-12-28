"""TAK user positions to CalTopo.

CalTopo takes positions from any tracker through its "custom tracker" link:

    GET https://caltopo.com/api/v1/position/report/<KEY>?id=<DEVICE>&lat=<lat>&lng=<lng>

No sign-in is needed. A position only shows on a map that has a locator for it: in CalTopo,
Add > Locator, type "Live Track - Fleet, Email, Other", and the ID <KEY>-<DEVICE>. CalTopo then
draws it as a live track called "FLEET:<KEY>-<DEVICE>".

The key is made up by whoever sets up the bridge (the setup page makes one). Each TAK user's
device name is their callsign with everything but letters and digits taken out, in capitals.
"""
from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from dataclasses import dataclass, field
from datetime import datetime

import aiohttp

from . import cot
from .backoff import Backoff, GiveUp
from .caltopo import CalTopoError, plain, read_text

log = logging.getLogger("to-caltopo")

PAUSE_AFTER_GIVING_UP = 300
FORGET_AFTER_SECONDS = 3600
MAX_USERS = 1000          # TAK users followed at once; more is a faulty or hostile TAK client
REPORT_GAP = 0.1          # at most 10 reports a second to CalTopo, however many users there are
REFUSED_IN_A_ROW = 5      # this many refused reports in a row, with none taken, counts as a failure (back off)


def clean(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", str(s or "")).upper()


_CONTROL = cot.NAME_CONTROL


def device_id(callsign: str) -> str:
    return clean(callsign)[:32]


def caltopo_device(key: str, callsign: str) -> str:
    """The deviceId CalTopo gives the live track, e.g. FLEET:TAKAB12CD-ALPHA1."""
    return f"FLEET:{clean(key)}-{device_id(callsign)}"


def is_ours(device: str, key: str) -> bool:
    """True for a CalTopo live track that the bridge itself feeds from TAK (so it isn't sent back to TAK)."""
    k = clean(key)
    return bool(k) and str(device or "").upper().startswith(f"FLEET:{k}-")


def meters(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    x = (lon2 - lon1) * math.cos((lat1 + lat2) / 2)
    return math.hypot(x, lat2 - lat1) * 6371000


@dataclass
class Pli:
    uid: str
    callsign: str
    group: str
    lat: float
    lon: float


STALE_GRACE = 60     # seconds a position may be past its own stale time (phones' clocks differ a little)


def _expired(stale: str | None, now: float | None = None) -> bool:
    """True when a position says itself that it went stale more than a minute ago. TAK Server can pass on a
    user's last position long after they went off the air; sent to CalTopo it would show as where they are now."""
    if not stale:
        return False
    try:
        t = datetime.fromisoformat(stale.strip().replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError, OSError):
        return False
    return t < (now or time.time()) - STALE_GRACE


def parse_pli(xml: str) -> Pli | None:
    """A TAK user's position report, or None for anything else (chat, markers, the bridge's own items)."""
    ev = cot.parse(xml)
    if ev is None or ev.tag != "event":
        return None
    typ, uid = ev.get("type", ""), ev.get("uid", "")
    if not typ.startswith("a-") or not uid or uid.startswith(cot.OWN_UID_PREFIXES):
        return None
    if _expired(ev.get("stale")):
        return None
    pt, det = ev.find("point"), ev.find("detail")
    if pt is None or det is None:
        return None
    contact, grp = det.find("contact"), det.find("__group")
    # TAK clients put a team (__group), their app version (takv) or a contact endpoint on their own position.
    if contact is None or not contact.get("callsign") or (grp is None and det.find("takv") is None
                                                          and not contact.get("endpoint")):
        return None
    try:
        lat, lon = float(pt.get("lat")), float(pt.get("lon"))
    except (TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):     # also catches nan
        return None
    if abs(lat) < 0.0001 and abs(lon) < 0.0001:     # 0,0 = no GPS fix yet
        return None
    if len(uid) > 200:
        return None
    # Names go into the log and onto the setup page: no line breaks or other control characters.
    callsign = _CONTROL.sub("", contact.get("callsign"))[:80]
    group = _CONTROL.sub("", grp.get("name", "") if grp is not None else "")[:40]
    if not callsign:
        return None
    return Pli(uid, callsign, group, lat, lon)


@dataclass
class User:
    uid: str
    callsign: str
    group: str = ""
    lat: float = 0.0
    lon: float = 0.0
    seen: float = 0.0
    sent_at: float = 0.0
    sent_where: tuple[float, float] | None = None
    sent: int = 0
    chosen: bool = False
    channels: set = field(default_factory=set)
    first: float = 0.0
    clash: str = ""          # another TAK user's callsign that makes the same locator ID
    no_id: bool = False      # the callsign makes no locator ID (said once in the log)


class PositionSender:
    """Collects TAK users' positions from the bridge's TAK connections and reports them to CalTopo."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.users: dict[str, User] = {}
        self.sent = 0
        self.state = "off"
        self.error = ""
        self.last_ok = 0.0
        bc = cfg["backoff"]
        self.backoff = Backoff("to-caltopo", bc["steps_seconds"], bc["max_consecutive_failures"])
        self._session: aiohttp.ClientSession | None = None
        self.task: asyncio.Task | None = None
        self.send = None                  # callback(channel, xml), set by the bridge, for the bridge's own contact
        self.heard: dict[str, int] = {}   # TAK user positions heard, by TAK connection
        self.last_announce = 0.0
        self.too_many = False
        self.refused = 0                  # reports refused in a row

    @property
    def s(self) -> dict:
        return self.cfg["to_caltopo"]

    @property
    def active(self) -> bool:
        return bool(self.s["enabled"] and clean(self.s["connect_key"]))

    def chosen(self, u: User) -> bool:
        s = self.s
        if s["users"] == "all":
            return True
        calls = {c.strip().upper() for c in s["callsigns"]}
        groups = {g.strip().lower() for g in s["groups"]}
        return u.callsign.upper() in calls or (bool(u.group) and u.group.lower() in groups)

    def on_cot(self, channel: str, xml: str) -> None:
        listen = self.s["channels"]
        if listen and channel not in listen:
            return
        p = parse_pli(xml)
        if p is None:
            return
        self.heard[channel] = self.heard.get(channel, 0) + 1
        u = self.users.get(p.uid)
        if u is None:
            if len(self.users) >= MAX_USERS:
                if not self.too_many:
                    log.warning("already following %d TAK users; new ones are left out", len(self.users))
                    self.too_many = True
                return
            u = self.users[p.uid] = User(p.uid, p.callsign, first=time.time())
            log.info("TAK user %s seen on %s", p.callsign, channel)
        u.callsign, u.group, u.lat, u.lon, u.seen = p.callsign, p.group, p.lat, p.lon, time.time()
        u.channels.add(channel)

    def due(self, now: float) -> list[User]:
        s = self.s
        every, still, move = float(s["every_seconds"]), float(s["still_seconds"]), float(s["min_move_meters"])
        out = []
        for uid, u in list(self.users.items()):
            if now - u.seen > FORGET_AFTER_SECONDS:
                self.users.pop(uid)
                self.too_many = False
        # Callsigns such as "Alpha 1" and "ALPHA-1" make the same locator ID. Sending both would make one
        # CalTopo track jump between two people, so while both are reporting, the one seen first keeps it.
        # Someone who has gone quiet doesn't hold it, so the same person on a new phone or app carries on.
        active = max(120.0, 2 * still)
        owners: dict[str, User] = {}
        for u in sorted(self.users.values(), key=lambda x: x.first):
            if device_id(u.callsign) and self.chosen(u) and now - u.seen <= active:
                owners.setdefault(device_id(u.callsign), u)
        for u in list(self.users.values()):
            u.chosen = self.chosen(u)
            owner = owners.get(device_id(u.callsign))
            taken = owner is not None and owner is not u
            clash = owner.callsign if taken and now - u.seen <= active else ""
            if clash and clash != u.clash:
                if clash == u.callsign:
                    log.warning("TAK user %s is reporting from two devices at once, so only the first one is sent to "
                                "CalTopo", u.callsign)
                else:
                    log.warning("TAK users %s and %s make the same locator ID (%s), so only %s is sent to CalTopo. "
                                "Give one of them a different callsign.", owner.callsign, u.callsign,
                                device_id(u.callsign), owner.callsign)
            u.clash = clash
            if taken:
                continue
            if u.sent_at > now:
                u.sent_at = 0.0              # the computer's clock was set back: don't wait for it to catch up
            if not device_id(u.callsign):
                # A callsign with no letters A-Z or digits (all symbols, or another alphabet) can't be a locator ID.
                if u.chosen and not u.no_id:
                    log.warning("TAK user %s can't be sent to CalTopo: a locator ID needs letters A-Z or digits in the "
                                "callsign", u.callsign)
                u.no_id = True
                continue
            u.no_id = False
            if not u.chosen or u.seen <= u.sent_at or now - u.sent_at < every:
                continue
            moved = u.sent_where is None or meters(u.sent_where, (u.lat, u.lon)) >= move
            if moved or now - u.sent_at >= still:
                out.append(u)
        return out

    def start(self) -> None:
        self.task = asyncio.create_task(self.run(), name="to-caltopo")

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except (asyncio.CancelledError, Exception):
                pass
        if self._session and not self._session.closed:
            await self._session.close()

    async def report(self, u: User) -> None:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=float(self.cfg["caltopo"]["timeout_seconds"])),
                                                  headers={"User-Agent": "caltopo-tak-bridge"})
        url = f"{self.cfg['caltopo']['url'].rstrip('/')}/api/v1/position/report/{clean(self.s['connect_key'])}"
        params = {"id": device_id(u.callsign), "lat": f"{u.lat:.6f}", "lng": f"{u.lon:.6f}"}
        ssl = bool(self.cfg["caltopo"].get("verify_tls", True))
        try:
            async with self._session.get(url, params=params, ssl=ssl, allow_redirects=False) as r:
                text = await read_text(r, 1_000_000)
                if 400 <= r.status < 500 and r.status not in (408, 429):
                    raise ValueError(f"CalTopo turned down {u.callsign}'s position ({r.status}): {text[:200]}")
                if r.status >= 300:
                    raise RuntimeError(f"CalTopo answered {r.status}: {text[:200]}")
        except (aiohttp.ClientError, TimeoutError, CalTopoError) as e:
            raise RuntimeError(plain(e, float(self.cfg["caltopo"]["timeout_seconds"]))) from e

    def announce(self) -> None:
        """Optionally show the bridge in TAK as a contact (a TAK user dot), like a TAK client does."""
        a = self.s
        if not (a["announce"] and self.send) or time.time() - self.last_announce < 60:
            return
        self.last_announce = time.time()
        for ch in self.cfg["tak"]["channels"]:
            xml = cot.point(uid=f"caltopo-tak-bridge-{ch}", cot_type="a-f-G-U-C", lat=float(a["announce_lat"]),
                            lon=float(a["announce_lon"]), callsign=a["announce_callsign"] or "CalTopo Bridge",
                            team=a["announce_team"] or "Cyan", stale_seconds=180,
                            remarks="The CalTopo TAK Bridge. It sends TAK users' positions to CalTopo.")
            self.send(ch, xml)

    async def run(self) -> None:
        while True:
            await asyncio.sleep(1)
            try:
                self.announce()
            except Exception:  # noqa: BLE001
                log.exception("could not send the bridge's own contact")
            if not self.active:
                self.state = "off"
                continue
            self.state = self.state if self.state in ("retrying", "paused") else "ok"
            now = time.time()
            for u in self.due(now):
                where = (u.lat, u.lon)       # what this report sends: a newer position can arrive while it's sent
                try:
                    await self.report(u)
                except asyncio.CancelledError:
                    raise
                except ValueError as e:      # this one report was refused: skip it, keep sending the others
                    self.error = str(e)
                    u.sent_at = now
                    self.refused += 1
                    if self.refused < REFUSED_IN_A_ROW:
                        log.warning("%s", e)
                        await asyncio.sleep(REPORT_GAP)      # still at most 10 reports a second
                        continue
                    # Every report is being refused (a wrong key, or CalTopo turning the bridge away):
                    # slow right down, as for any other failure, instead of asking again every few seconds.
                    self.refused = 0
                    self.state = "retrying"
                    try:
                        await self.backoff.fail(e)
                    except GiveUp as g:
                        self.state = "paused"
                        log.error("%s. Trying again in %d minutes.", g, PAUSE_AFTER_GIVING_UP // 60)
                        self.backoff.failures = 0
                        await asyncio.sleep(PAUSE_AFTER_GIVING_UP)
                    break
                except Exception as e:  # noqa: BLE001
                    self.state, self.error = "retrying", str(e)
                    try:
                        await self.backoff.fail(e)
                    except GiveUp as g:
                        self.state = "paused"
                        log.error("%s. Trying again in %d minutes.", g, PAUSE_AFTER_GIVING_UP // 60)
                        self.backoff.failures = 0
                        await asyncio.sleep(PAUSE_AFTER_GIVING_UP)
                    break
                self.backoff.ok()
                self.refused = 0
                if u.sent == 0:
                    log.info("sending %s to CalTopo as %s-%s", u.callsign, clean(self.s["connect_key"]), device_id(u.callsign))
                u.sent_at, u.sent_where = now, where
                u.sent += 1
                self.sent += 1
                self.state, self.error, self.last_ok = "ok", "", time.time()
                await asyncio.sleep(REPORT_GAP)

    def status(self, linked: dict[str, list[str]]) -> dict:
        key = clean(self.s["connect_key"])
        users = []
        for u in sorted(self.users.values(), key=lambda x: x.callsign.lower()):
            dev = caltopo_device(key, u.callsign)
            dev_id = device_id(u.callsign)
            users.append({"callsign": u.callsign, "group": u.group, "locator": f"{key}-{dev_id}" if dev_id else "",
                          "chosen": self.chosen(u), "seen": u.seen, "sent_at": u.sent_at, "sent": u.sent,
                          "maps": linked.get(dev, []) if dev_id else [], "clash": u.clash, "no_id": not dev_id})
        return {"enabled": bool(self.s["enabled"]), "key": key, "heard": self.heard, "state": self.state, "error": self.error,
                "last_ok": self.last_ok, "sent": self.sent, "users": users}
