"""The bridge: follows each chosen CalTopo map and keeps TAK showing the same picture."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path

from . import __version__, cot, files
from .backoff import Backoff, GiveUp
from .caltopo import CalTopoClient, CalTopoError, CalTopoRefused, MapCache
from .config import ConfigError, load_config, local_path, map_settings
from .mapping import Item, Mapper, Mover
from .fromtak import FromTak
from .positions import PositionSender
from .secrets import store_for
from .tak import TakConnection, warn_expiry

log = logging.getLogger("bridge")

EXIT_OK, EXIT_REFUSED, EXIT_GAVE_UP = 0, 3, 4
RETRY_REFUSED_SECONDS = 300
REFUSED_WHY = ("CalTopo refused the saved credential for every map. Check the account ID and credential on the "
               "CalTopo screen, and that this computer's clock is right (CalTopo turns down requests from a clock "
               "that is a few minutes off), then press Start.")


class MapWatcher:
    """One CalTopo map: reads its changes, works out what TAK should show, sends the difference."""

    def __init__(self, bridge: "Bridge", ms: dict):
        self.b = bridge
        self.ms = ms
        self.id = ms["id"]
        self.cache = MapCache(self.id)
        self.mover = Mover()
        self.mapper = Mapper(bridge.cfg, ms, self.mover)
        self.mapper.made_from_tak = bridge.fromtak.made_here(self.id)
        self.sent: dict[str, tuple[str, str]] = {}   # uid -> (fingerprint, channel)
        self.current: dict[str, Item] = {}
        self.last_full = 0.0
        self.last_resend = 0.0
        self.state = "starting"
        self.error = ""
        self.last_ok = 0.0
        self.refused = False
        bc = bridge.cfg["backoff"]
        self.backoff = Backoff(f"caltopo:{self.id}", bc["steps_seconds"], bc["max_consecutive_failures"])
        self.task: asyncio.Task | None = None
        self.wake = asyncio.Event()

    @property
    def receiving(self) -> bool:
        return self.ms["direction"] in ("both", "receive")

    def start(self) -> None:
        self.task = asyncio.create_task(self.run(), name=f"map-{self.id}")

    async def stop(self, remove: bool) -> None:
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except (asyncio.CancelledError, Exception):
                pass
        if remove:
            for uid, (_, ch) in self.sent.items():
                self.b.send(ch, cot.delete(uid))
            self.sent.clear()

    def retune(self, ms: dict) -> None:
        """New settings for this map (filters, channels) without reading it all again."""
        self.ms = ms
        self.mapper = Mapper(self.b.cfg, ms, self.mover)
        self.mapper.made_from_tak = self.b.fromtak.made_here(self.id)
        self.wake.set()

    async def run(self) -> None:
        if not self.receiving:
            log.info("map %s (%s) is set to send only: nothing from it goes to TAK. It is still read once a minute "
                     "to see which TAK users have a locator on it.", self.id, self.ms["title"])
        cc = self.b.cfg["caltopo"]
        full_every = float(cc["full_refresh_minutes"]) * 60
        while True:
            try:
                full = not self.cache.loaded or time.monotonic() - self.last_full > full_every
                res = await self.b.caltopo.since(self.id, 0 if full else self.cache.timestamp - 500)
                self.cache.apply(res, full=full)
                if full:
                    self.last_full = time.monotonic()
                self.backoff.ok()
                self.state, self.error, self.last_ok, self.refused = "ok", "", time.time(), False
                if self.receiving:
                    self.publish()
                else:
                    self.state = "send only"
            except asyncio.CancelledError:
                raise
            except CalTopoRefused as e:
                self.state, self.error, self.refused = "refused", str(e), True
                log.error("map %s: %s. Trying again in %d minutes.", self.id, e, RETRY_REFUSED_SECONDS // 60)
                self.b.check_all_refused()
                await self._sleep(RETRY_REFUSED_SECONDS)
                continue
            except CalTopoError as e:
                self.state, self.error = "retrying", str(e)
                fresh = asyncio.create_task(self._keep_tak_fresh(), name=f"map-{self.id}-fresh")
                try:
                    await self.backoff.fail(e)
                except GiveUp as g:
                    self.state = "unreachable"
                    log.error("%s. Trying again every %d minutes.", g, RETRY_REFUSED_SECONDS // 60)
                    self.backoff.failures = 0
                    await self._sleep(RETRY_REFUSED_SECONDS)
                finally:
                    fresh.cancel()
                    try:
                        await fresh
                    except asyncio.CancelledError:
                        pass
                continue
            except Exception as e:  # noqa: BLE001
                self.state, self.error = "error", f"{type(e).__name__}: {e}"
                log.exception("map %s: unexpected problem", self.id)
                await self._sleep(60)
                continue
            await self._sleep(float(cc["update_seconds"]) if self.receiving else 60)

    async def _keep_tak_fresh(self) -> None:
        """While CalTopo can't be reached, keep sending TAK the map as it last was, so it doesn't fade out of TAK.
        Live tracks still drop off once they haven't reported for live_minutes."""
        while True:
            if self.receiving and self.cache.loaded:
                try:
                    self.publish()
                except Exception:  # noqa: BLE001 - keeping TAK fresh must never stop the map's own retries
                    log.exception("map %s: couldn't send TAK the map as it last was", self.id)
            await asyncio.sleep(min(30.0, float(self.b.cfg["tak"]["resend_seconds"])))

    async def _sleep(self, seconds: float) -> None:
        self.wake.clear()
        try:
            await asyncio.wait_for(self.wake.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    def publish(self, force: bool = False) -> None:
        """Send TAK whatever is new or changed, delete what has gone, refresh the rest now and then."""
        if not self.receiving:
            return                  # a send-only map never shows in TAK, also when its settings change
        self.mapper.made_from_tak = self.b.fromtak.made_here(self.id)
        items = self.mapper.items(self.cache)
        resend = force or time.time() - self.last_resend > float(self.b.cfg["tak"]["resend_seconds"])
        if self.id in self.b.fromtak.creating:
            # An item drawn in TAK is being written to this map, and CalTopo hasn't said its ID yet. This read
            # may already hold it, and it mustn't go back to TAK as a copy: anything new waits for the next read.
            items = {uid: it for uid, it in items.items() if uid in self.sent}
        sent_new = 0
        for uid, it in items.items():
            fp = cot.fingerprint(it.xml)
            old = self.sent.get(uid)
            if old and old[1] != it.channel:
                self.b.send(old[1], cot.delete(uid))
            changed = old != (fp, it.channel)
            if resend or changed:
                self.b.send(it.channel, it.xml)
                self.sent[uid] = (fp, it.channel)
                sent_new += changed
        gone = [u for u in self.sent if u not in items]
        for uid in gone:
            self.b.send(self.sent[uid][1], cot.delete(uid))
            self.sent.pop(uid)
        if resend:
            self.last_resend = time.time()
        if sent_new or gone:
            log.info("map %s (%s): %d new or changed, %d removed, %d on TAK", self.id, self.ms["title"],
                     sent_new, len(gone), len(items))
        self.current = items

    def resend_channel(self, channel: str) -> None:
        for it in self.current.values():
            if it.channel == channel:
                self.b.send(channel, it.xml)

    def status(self) -> dict:
        seen: dict[str, set] = {}
        for it in self.current.values():
            seen.setdefault(it.kind, set()).add(it.feature)   # a live track and its trail count once
        counts = {k: len(v) for k, v in seen.items()}
        return {"id": self.id, "title": self.ms["title"], "direction": self.ms["direction"], "state": self.state,
                "error": self.error, "last_ok": self.last_ok, "on_tak": counts,
                "on_map": len(self.cache.features)}


def _used(cfg: dict, section: str) -> dict:
    """The part of a settings section the bridge's connections use. tak.api_port is only for the setup page's
    Icons screen, so changing it doesn't reconnect TAK."""
    part = dict(cfg[section])
    if section == "tak":
        part.pop("api_port", None)
    return part


class Bridge:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.stopped = asyncio.Event()
        self.reconnect = asyncio.Event()
        self.exit_code = EXIT_OK
        self.tak: dict[str, TakConnection] = {}
        self.maps: dict[str, MapWatcher] = {}
        self.secrets = store_for(cfg)
        self._mtimes = self._config_mtimes()
        self._certs = self._cert_mtimes()
        self.started = time.time()
        self._status_failing = False
        self.caltopo: CalTopoClient | None = None
        self.positions = PositionSender(cfg)
        self.positions.send = self.send
        self.paused = False
        folder = Path(cfg["_path"]).parent
        # The setup page's Stop, Start and Restart buttons leave these files for the bridge to find.
        self.fromtak = FromTak(cfg, folder)
        self.stop_flag = folder / "bridge.stopped"
        self.restart_flag = folder / "bridge.restart"

    def _make_caltopo(self) -> CalTopoClient:
        cc = self.cfg["caltopo"]
        return CalTopoClient(cc["url"], cc["team_id"], self.secrets.get(cc["credential_id_env"]),
                             self.secrets.get(cc["credential_secret_env"]), float(cc["timeout_seconds"]),
                             verify_tls=bool(cc.get("verify_tls", True)))

    # --- TAK -------------------------------------------------------------------------------

    def send(self, channel: str, xml: str) -> None:
        if self.paused:
            return
        conn = self.tak.get(channel)
        if conn is None:
            log.error("no TAK connection called %r; dropping a message", channel)
            return
        conn.send(xml)

    async def _tak_gave_up(self, why: str) -> None:
        log.error("TAK connection gave up: %s", why)
        self.exit_code = EXIT_GAVE_UP
        self.stopped.set()

    def _start_tak(self) -> None:
        warn_expiry("The TAK Server's certificate authority", self.cfg["tak"].get("ca_file") or "")
        for name, ch in self.cfg["tak"]["channels"].items():
            warn_expiry(f"The certificate for TAK connection {name}", ch.get("cert_file") or "")
            conn = TakConnection(name, self.cfg, self._tak_gave_up, password=self.secrets.get(ch.get("key_password_env", "")))
            conn.on_connect = self._tak_connected
            conn.on_message = self._on_tak_message
            self.tak[name] = conn
            conn.start()

    def _on_tak_message(self, channel: str, xml: str) -> None:
        self.positions.on_cot(channel, xml)
        self.fromtak.on_cot(channel, xml)

    def _tak_connected(self, channel: str) -> None:
        for w in self.maps.values():
            w.resend_channel(channel)

    # --- maps ------------------------------------------------------------------------------

    def _wanted(self) -> dict[str, dict]:
        return {ms["id"]: ms for ms in (map_settings(self.cfg, m) for m in self.cfg["maps"]) if ms["id"]}

    async def sync_maps(self) -> None:
        wanted = self._wanted()
        self.fromtak.maps = list(wanted.values())
        self.fromtak.cfg = self.cfg
        for mid in [m for m in self.maps if m not in wanted]:
            log.info("map %s was taken off the list; removing its items from TAK", mid)
            await self.maps.pop(mid).stop(remove=True)
        for mid, ms in wanted.items():
            w = self.maps.get(mid)
            if w is None:
                log.info("following map %s (%s), %s", mid, ms["title"], ms["direction"])
                w = self.maps[mid] = MapWatcher(self, ms)
                w.start()
            elif w.ms != ms:
                if w.ms["direction"] != ms["direction"]:
                    await w.stop(remove=not (ms["direction"] in ("both", "receive")))
                    w = self.maps[mid] = MapWatcher(self, ms)
                    w.start()
                else:
                    log.info("new settings for map %s (%s)", mid, ms["title"])
                    w.retune(ms)
                    w.publish(force=True)
        if not wanted:
            log.warning("no maps are chosen yet. Pick some on the setup page, or list them under maps: in %s",
                        self.cfg["_path"])

    def check_all_refused(self) -> None:
        """When CalTopo has turned down the credential for every map and none has ever worked, stop the way
        the setup page's Stop button does, and say why. The program keeps running, so nothing (Windows' task,
        Docker's restart rule) starts it again and tries the wrong secret over and over. Without a credential
        (public maps) the bridge just keeps trying."""
        live = [w for w in self.maps.values() if w.receiving]
        if self.caltopo.signed and live and all(w.refused and not w.last_ok for w in live):
            log.error("CalTopo refused every map, so the bridge has stopped. Check the CalTopo screen on the setup page "
                      "(account ID, credential) and this computer's clock, then press Start on the Status screen.")
            try:
                self.stop_flag.write_text(REFUSED_WHY + "\n", encoding="utf-8")
                self.reconnect.set()
            except OSError:
                self.exit_code = EXIT_REFUSED
                self.stopped.set()

    # --- settings changes while running ----------------------------------------------------

    def _config_mtimes(self) -> tuple:
        p = Path(self.cfg["_path"])
        out = []
        for f in (p, local_path(p), p.parent / "secrets.json"):
            try:
                out.append(f.stat().st_mtime)
            except OSError:
                out.append(0)
        return tuple(out)

    def _cert_mtimes(self) -> dict[str, float]:
        """When each TAK certificate and key file last changed. Loading a new one on the setup page's TAK screen
        keeps its file name, so the settings themselves don't change: the files have to be watched too."""
        t = self.cfg["tak"]
        files = [t.get("ca_file")] + [c.get(k) for c in t["channels"].values() for k in ("cert_file", "key_file")]
        out = {}
        for f in filter(None, files):
            try:
                out[f] = Path(f).stat().st_mtime
            except OSError:
                out[f] = 0
        return out

    def _take_restart_request(self) -> bool:
        if self.restart_flag.exists():
            try:
                self.restart_flag.unlink()
            except OSError:
                pass
            return True
        return False

    async def _watch_config(self) -> None:
        while True:
            try:
                if await self._watch_once():
                    return
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the watcher must keep going, or Stop and Restart stop working
                log.exception("checking the settings for changes failed; trying again")
                await asyncio.sleep(10)

    async def _watch_once(self) -> bool:
        """One look for a Stop, Restart or settings change. True when the bridge should reconnect."""
        while True:
            await asyncio.sleep(2)
            if self.stop_flag.exists():
                log.info("stopped from the setup page")
                self.reconnect.set()
                return True
            if self._take_restart_request():
                log.info("restarting, as asked on the setup page")
                self.reconnect.set()
                return True
            m = self._config_mtimes()
            if m == self._mtimes and self._cert_mtimes() == self._certs:
                continue
            await asyncio.sleep(1)            # a certificate comes with its key: let both be written first
            m, certs = self._config_mtimes(), self._cert_mtimes()
            certs_changed = certs != self._certs
            if m == self._mtimes:
                self._certs = certs
                log.info("a TAK certificate was replaced: reconnecting with the new one")
                self.reconnect.set()
                return True
            secrets_changed = m[2] != self._mtimes[2]
            self._mtimes = m
            try:
                new = load_config(self.cfg["_path"])
            except (ConfigError, OSError, ValueError) as e:
                log.error("the settings changed but can't be used, so the old ones stay in force: %s", e)
                continue
            changed = ([s for s in ("caltopo", "tak") if _used(new, s) != _used(self.cfg, s)]
                       + (["saved passwords"] if secrets_changed else [])
                       + (["TAK certificates"] if certs_changed else []))
            key_changed = new["to_caltopo"]["connect_key"] != self.cfg["to_caltopo"]["connect_key"]
            self.cfg = new
            self.positions.cfg = new
            self._certs = self._cert_mtimes()
            if changed:
                log.info("the %s changed: reconnecting with the new settings", " and ".join(changed))
                self.reconnect.set()
                return True
            if key_changed:
                for w in self.maps.values():
                    w.retune(w.ms)
            log.info("settings reloaded")
            await self.sync_maps()

    def _linked(self) -> dict[str, list[str]]:
        """Which maps have a locator for each CalTopo device ID (deviceId -> map titles)."""
        out: dict[str, list[str]] = {}
        for w in self.maps.values():
            for f in w.cache.features.values():
                p = f.get("properties") or {}
                dev = str(p.get("deviceId") or "").upper()
                if dev.startswith("FLEET:"):
                    out.setdefault(dev, []).append(w.ms["title"])
        return out

    async def _write_status(self) -> None:
        path = self.cfg.get("status_file") or ""
        said = ""
        while path:
            await asyncio.sleep(5)
            try:
                self._status_once(path)
                said = ""
            except Exception as e:  # noqa: BLE001 - the setup page reads this file; one bad round must not end it
                if repr(e) != said:   # once per problem, not every 5 seconds
                    log.exception("could not put together the status for the setup page")
                    said = repr(e)

    def _paused_why(self) -> str:
        """The first line of the Stop file: why the bridge is stopped (the Stop button, or CalTopo refusing it)."""
        if not self.paused:
            return ""
        try:
            return self.stop_flag.read_text(encoding="utf-8", errors="replace").splitlines()[0][:300]
        except (OSError, IndexError):
            return ""

    def _status_once(self, path: str) -> None:
        data = {
            "time": time.time(), "started": self.started, "paused": self.paused, "paused_why": self._paused_why(),
            "pid": os.getpid(), "site": self.cfg.get("site", ""), "version": __version__,
            "caltopo": {"url": self.cfg["caltopo"]["url"], "signed": bool(self.caltopo and self.caltopo.signed)},
            "tak": {n: {"connected": c.connected.is_set(), "sent": c.sent, "received": c.received,
                        "types": dict(c.types.most_common(8)), "error": c.error} for n, c in self.tak.items()},
            "maps": [w.status() for w in self.maps.values()],
            "to_caltopo": self.positions.status(self._linked()),
            "from_tak": self.fromtak.status(),
        }
        try:
            files.save(path, json.dumps(data, indent=1), sync=False)     # written again in 5 seconds anyway
        except OSError as e:
            if not self._status_failing:       # once, not every 5 seconds
                log.warning("can't write %s (%s).%s Until then the setup page and Docker's health check can't see "
                            "that the bridge is running.", path, e.strerror or e,
                            " The disk is full: free some space." if files.disk_full(e) else "")
            self._status_failing = True
            return
        if self._status_failing:
            self._status_failing = False
            log.info("the status for the setup page can be written again")

    async def run(self) -> int:
        self._take_restart_request()          # a Restart pressed while the bridge wasn't running
        status = asyncio.create_task(self._write_status())
        self.positions.start()
        self.fromtak.start()
        while True:
            if self.stop_flag.exists():
                self.paused = True
                self.caltopo = None
                self.fromtak.client = None
                log.info("the bridge is stopped. Press Start on the setup page to start it again.")
                while self.stop_flag.exists() and not self.stopped.is_set():
                    await asyncio.sleep(2)
                self._take_restart_request()
                self.paused = False
                if self.stopped.is_set():
                    break
                try:
                    self.cfg = load_config(self.cfg["_path"])
                    self.positions.cfg = self.cfg
                    self._mtimes = self._config_mtimes()
                    self._certs = self._cert_mtimes()
                except (ConfigError, OSError, ValueError) as e:
                    log.error("the settings can't be used, so the old ones stay in force: %s", e)
                log.info("started from the setup page")
            self.caltopo = self._make_caltopo()
            self.fromtak.client = self.caltopo
            self.started = time.time()          # the Status screen's "Started": this start, not the program's
            log.info("CalTopo TAK Bridge starting: %s, %s maps, TAK %s:%s", self.cfg["caltopo"]["url"],
                     len(self.cfg["maps"]), self.cfg["tak"]["host"], self.cfg["tak"]["port"])
            if not self.caltopo.signed:
                log.warning("no CalTopo credential is saved. Only maps shared so anyone with the link can view them will work.")
            self._start_tak()
            await self.sync_maps()
            watch = asyncio.create_task(self._watch_config())
            waits = [asyncio.create_task(self.stopped.wait()), asyncio.create_task(self.reconnect.wait())]
            await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
            for t in waits + [watch]:
                t.cancel()
            for w in list(self.maps.values()):
                await w.stop(remove=False)
            self.maps.clear()
            for c in self.tak.values():
                await c.stop()
            self.tak.clear()
            await self.caltopo.close()
            if self.stopped.is_set():
                break
            self.reconnect.clear()
        status.cancel()
        await self.positions.stop()
        await self.fromtak.stop()
        log.info("bridge stopped (exit %d)", self.exit_code)
        return self.exit_code
