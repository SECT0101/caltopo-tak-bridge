"""Talking to CalTopo (or SARTopo, or CalTopo Desktop).

CalTopo's supported way in for a program is a Team "service account". A team admin makes one on
the Team Admin page and gets a credential ID and a secret. Every request then carries:

    id         the credential ID
    expires    a time two minutes ahead, in milliseconds
    signature  base64 HMAC-SHA256, keyed with the base64-decoded secret, over
               "<METHOD> <path>\\n<expires>\\n<JSON body, POST only>"

A map shared so that anyone with the link can view it can also be read with no credential at
all, which is how the old Node-RED flow worked. CalTopo Desktop on a local network takes
unsigned requests too.
"""
from __future__ import annotations

import base64
import binascii
import copy
import hashlib
import hmac
import json
import logging
import time
from typing import Any

import aiohttp

log = logging.getLogger("caltopo")


class CalTopoError(RuntimeError):
    """A request that failed but may work if tried again later."""


class CalTopoRefused(CalTopoError):
    """CalTopo turned the credential (or the map) down. Trying again won't help."""


class CalTopoRejected(CalTopoError):
    """CalTopo understood the request and said no to what was in it (400, 409, 413...). Sending the same
    thing again won't help, so it isn't retried."""


# The biggest map answer read. Anyone who can edit a map can make it huge (hundreds of long tracks), and the
# bridge holds several copies of a map while reading it: about 9 bytes of memory for each byte of the answer.
# 48 MB is still several times a big search's map (a 12-hour track at one point a second is about 3 MB).
MAX_ANSWER_BYTES = 48 * 1024 * 1024
FUTURE_SLACK_MS = 5 * 60 * 1000        # a track point dated later than this ahead of now has a wrong clock


def _is_time(t) -> bool:
    return isinstance(t, (int, float)) and not isinstance(t, bool) and t == t


def _last_sane_time(pts: list, limit: float) -> float:
    """The time (ms) of the newest track point that isn't dated in the future (after limit), or -1 for none.

    A tracker with a wrong clock can send one point dated far ahead. Comparing new points with
    that one would drop every point after it until the next full read. Read from the end, so only the points
    dated in the future at the end of the track are passed over."""
    for c in reversed(pts):
        t = c[3] if isinstance(c, list) and len(c) > 3 else None
        if _is_time(t) and t <= limit:
            return t
    return -1


def _ahead(pts: list, limit: float) -> set:
    """The times of the points dated in the future (after limit)."""
    return {c[3] for c in pts if isinstance(c, list) and len(c) > 3 and _is_time(c[3]) and c[3] > limit}


def _too_big(limit: int) -> str:
    return (f"the map is too big for the bridge (CalTopo's answer is over {limit // (1024 * 1024)} MB). Delete or "
            "shorten long tracks on it, or split it into more than one map")


async def read_text(r: aiohttp.ClientResponse, limit: int = MAX_ANSWER_BYTES) -> str:
    """The body of an answer, as text, refusing one bigger than the limit."""
    if r.content_length is not None and r.content_length > limit:
        raise CalTopoError(_too_big(limit))
    parts, size = [], 0
    while True:
        chunk = await r.content.read(65536)
        if not chunk:
            break
        size += len(chunk)
        if size > limit:
            raise CalTopoError(_too_big(limit))
        parts.append(chunk)
    data = b"".join(parts)
    try:
        return data.decode(r.charset or "utf-8", "replace")
    except LookupError:                     # a character set Python doesn't know
        return data.decode("utf-8", "replace")


def plain(e: BaseException, seconds: float | None = None) -> str:
    """A failed connection in words for the log and the setup page. A time-out has no message of its own, so
    on its own it showed as a bare "TimeoutError: "."""
    if isinstance(e, TimeoutError):
        return f"no answer from CalTopo within {seconds:g} seconds" if seconds else "no answer from CalTopo in time"
    return f"{type(e).__name__}: {e}" if str(e) else type(e).__name__


def sign(secret_b64: str, method: str, path: str, expires: int, body: str = "") -> str:
    data = f"{method.upper()} {path}\n{expires}\n"
    if method.upper() == "POST":
        data += body
    try:
        key = base64.b64decode(secret_b64)
    except (binascii.Error, ValueError) as e:
        # A secret copied short, or with extra characters. Trying again won't help: say what to fix.
        raise CalTopoRefused("the saved CalTopo credential secret isn't in the right form. Copy it again, whole, "
                             "on the CalTopo screen") from e
    return base64.b64encode(hmac.new(key, data.encode("utf-8"), hashlib.sha256).digest()).decode("ascii")


class CalTopoClient:
    def __init__(self, url: str, team_id: str = "", credential_id: str = "", secret: str = "",
                 timeout: float = 20, session: aiohttp.ClientSession | None = None, verify_tls: bool = True):
        self.base = url.rstrip("/")
        self.team_id = team_id
        self.credential_id = credential_id
        self.secret = secret
        self.timeout = aiohttp.ClientTimeout(total=timeout)
        self._session = session
        self._own_session = session is None
        self.verify_tls = verify_tls
        self.closed = False

    @property
    def signed(self) -> bool:
        return bool(self.credential_id and self.secret)

    async def _s(self) -> aiohttp.ClientSession:
        if self.closed:
            # Closed on Stop or Restart. A request still on its way must not open a new connection that
            # nothing closes again.
            raise CalTopoError("the bridge is restarting its CalTopo connection")
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=self.timeout, headers={"User-Agent": "caltopo-tak-bridge"})
            self._own_session = True
        return self._session

    async def close(self) -> None:
        self.closed = True
        if self._own_session and self._session and not self._session.closed:
            await self._session.close()

    def _params(self, method: str, path: str, body: str = "") -> dict[str, str]:
        params: dict[str, str] = {}
        if self.signed:
            expires = int(time.time() * 1000) + 120_000
            params = {"id": self.credential_id, "expires": str(expires),
                      "signature": sign(self.secret, method, path, expires, body)}
        if method.upper() == "POST":
            params["json"] = body
        elif self.signed:
            params["json"] = ""
        return params

    async def request(self, method: str, path: str, body: Any = None) -> Any:
        """Send one request and return the "result" part of CalTopo's answer."""
        method = method.upper()
        text = json.dumps(body, separators=(",", ":")) if body is not None else ""
        params = self._params(method, path, text)
        s = await self._s()
        url = self.base + path
        ssl = bool(self.verify_tls)            # True: check the certificate as usual
        try:
            if method == "POST":
                r = await s.post(url, data=params, ssl=ssl, allow_redirects=False)
            elif method == "DELETE":
                r = await s.delete(url, params=params, ssl=ssl, allow_redirects=False)
            else:
                r = await s.get(url, params=params, ssl=ssl, allow_redirects=False)
            async with r:
                raw = await read_text(r)
                if r.status in (401, 403):
                    clock = (" If the credential is right, check this computer's clock: signed requests carry the "
                             "time, and CalTopo turns them down when it is a few minutes off." if self.signed else "")
                    raise CalTopoRefused(f"CalTopo refused the request ({r.status}): {raw[:200]}{clock}")
                if r.status == 404:
                    raise CalTopoRefused(f"CalTopo has no {path} (404): is the map ID right, and does the credential have access?")
                if 400 <= r.status < 500 and r.status not in (408, 429):
                    raise CalTopoRejected(f"CalTopo turned it down ({r.status}): {raw[:200]}")
                if r.status >= 300:
                    raise CalTopoError(f"CalTopo answered {r.status}: {raw[:200]}")
        except (aiohttp.ClientError, TimeoutError) as e:
            raise CalTopoError(plain(e, self.timeout.total)) from e
        try:
            j = json.loads(raw)
        except (ValueError, RecursionError) as e:     # RecursionError: nested deeper than Python can read
            raise CalTopoError(f"CalTopo sent something that isn't JSON the bridge can read: {raw[:120]!r}") from e
        if isinstance(j, dict) and j.get("status") not in (None, "ok"):
            msg = str(j.get("message") or j.get("status"))
            if "auth" in msg.lower() or "permission" in msg.lower() or "signature" in msg.lower():
                raise CalTopoRefused(f"CalTopo refused the request: {msg}")
            raise CalTopoError(f"CalTopo error: {msg}")
        return j.get("result") if isinstance(j, dict) and "result" in j else j

    async def activate(self, code: str) -> dict:
        """CalTopo's device sign-in (what CalTopo Desktop uses): swap a one-time code for a credential
        tied to the signed-in user's own account. Returns {"id", "key", "account"}."""
        s = await self._s()
        try:
            async with s.get(self.base + "/api/v1/activate", params={"code": code},
                             ssl=bool(self.verify_tls), allow_redirects=False) as r:
                raw = await read_text(r, 1_000_000)
                if r.status >= 300:
                    raise CalTopoError(f"CalTopo answered {r.status}: {raw[:200]}")
        except (aiohttp.ClientError, TimeoutError) as e:
            raise CalTopoError(plain(e, self.timeout.total)) from e
        try:
            j = json.loads(raw)
            j = j.get("result", j) if isinstance(j, dict) else {}
            out = {"id": str(j["code"]), "key": str(j["key"]), "account": str(j["account"]["id"])}
        except (ValueError, KeyError, TypeError, RecursionError) as e:
            raise CalTopoError("CalTopo's answer didn't hold a credential") from e
        if not (out["id"] and out["key"] and out["account"]):
            raise CalTopoError("CalTopo's answer didn't hold a credential")
        return out

    # --- reading -------------------------------------------------------------------------

    async def list_maps(self) -> list[dict]:
        """Every map the team owns, newest change first: [{id, title, updated, folder}]."""
        if not self.team_id:
            raise CalTopoRefused("no team ID is set, so the map list can't be read")
        res = await self.request("GET", f"/api/v1/acct/{self.team_id}/since/0")
        feats = res.get("features") if isinstance(res, dict) else None
        if not isinstance(feats, list):
            raise CalTopoError(f"CalTopo sent a map list of the wrong shape ({type(res).__name__})")
        # Anything not shaped like a CalTopo item is skipped, so one odd entry can't break the Maps screen.
        feats = [f for f in feats if isinstance(f, dict) and isinstance(f.get("properties") or {}, dict)]
        from .cot import NAME_CONTROL       # titles go into the log and the page: no line breaks or direction marks
        folders = {f.get("id"): NAME_CONTROL.sub("", str((f.get("properties") or {}).get("title", "")))
                   for f in feats if (f.get("properties") or {}).get("class") == "UserFolder"}
        out = []
        for f in feats:
            p = f.get("properties") or {}
            if p.get("class") != "CollaborativeMap" or not isinstance(f.get("id"), str) or not f["id"]:
                continue
            if p.get("accountId") and p.get("accountId") != self.team_id:
                continue
            updated = p.get("updated")
            updated = int(updated) if isinstance(updated, (int, float)) and not isinstance(updated, bool) \
                and 0 <= updated < 1e15 else 0
            out.append({"id": f["id"], "title": NAME_CONTROL.sub("", str(p.get("title") or "")) or f["id"], "updated": updated,
                        "folder": folders.get(p.get("folderId"), "") if isinstance(p.get("folderId"), str) else ""})
        out.sort(key=lambda m: -m["updated"])
        return out

    async def since(self, map_id: str, ts: int) -> dict:
        return await self.request("GET", f"/api/v1/map/{map_id}/since/{max(0, int(ts))}")


def _well_formed(f) -> bool:
    if not isinstance(f, dict) or not isinstance(f.get("id"), str) or not f["id"]:
        return False
    p, g = f.get("properties"), f.get("geometry")
    if p is not None and not isinstance(p, dict):
        return False
    if p and p.get("class") is not None and not isinstance(p.get("class"), str):
        return False
    return g is None or isinstance(g, dict)


class MapCache:
    """A copy of one map, kept up to date from CalTopo's "what changed since" answers.

    A full answer (since 0) lists every feature plus "ids" (feature IDs by class). Later answers
    hold only the features that changed. When something is added or deleted the answer carries
    a fresh "ids" list, and anything missing from it has been deleted. Live tracks can send only
    their newest points ("incremental" geometry), which are added to the end of the track.
    """

    def __init__(self, map_id: str):
        self.map_id = map_id
        self.features: dict[str, dict] = {}   # "<class>/<id>" -> feature
        self.timestamp = 0
        self.loaded = False
        # Per live track: the times of its points dated in the future, kept as points are added, so a long
        # track isn't read in full at every change to find them.
        self.ahead: dict[str, set] = {}

    @staticmethod
    def key(f: dict) -> str:
        return f"{(f.get('properties') or {}).get('class', '')}/{f.get('id')}"

    def apply(self, result: dict, full: bool = False) -> tuple[set[str], set[str]]:
        """Merge one answer. Returns (changed keys, deleted keys)."""
        changed: set[str] = set()
        deleted: set[str] = set()
        if not isinstance(result, dict):
            raise CalTopoError(f"CalTopo sent a map answer of the wrong shape ({type(result).__name__})")
        state = result.get("state") if isinstance(result.get("state"), dict) else {}
        incoming = state.get("features") if isinstance(state.get("features"), list) else []
        # One odd item must not stop the whole map: anything not shaped like a CalTopo feature is skipped.
        incoming = [f for f in incoming if _well_formed(f)]
        if full:
            old = set(self.features)
            self.features = {}
            self.ahead = {}
        for f in incoming:
            p = f.get("properties") or {}
            if not p.get("class"):
                # A change with no class: find the feature it belongs to.
                match = [k for k in self.features if k.endswith("/" + f["id"])]
                if not match:
                    continue
                k = match[0]
            else:
                k = self.key(f)
            cur = self.features.get(k)
            if cur is None:
                self.features[k] = copy.deepcopy(f)
                self.ahead.pop(k, None)
                changed.add(k)
                continue
            if "title" in p and cur.get("properties") != p:
                cur["properties"] = copy.deepcopy(p)
                changed.add(k)
            g = f.get("geometry")
            if g and cur.get("geometry") != g:
                cg = cur.get("geometry")
                if (g.get("incremental") and isinstance(cg, dict) and cg.get("incremental")
                        and cg.get("type") == "LineString" and isinstance(cg.get("coordinates"), list)
                        and isinstance(g.get("coordinates"), list)):
                    pts = cg["coordinates"]
                    limit = time.time() * 1000 + FUTURE_SLACK_MS
                    last_t = _last_sane_time(pts, limit)
                    # Points already held that are dated in the future aren't added again when CalTopo sends
                    # them once more with the next change.
                    held = self.ahead.get(k)
                    if held is None:
                        held = self.ahead[k] = _ahead(pts, limit)
                    add = [c for c in g["coordinates"]
                           if isinstance(c, list) and len(c) > 3 and _is_time(c[3]) and c[3] > last_t
                           and c[3] not in held]
                    pts.extend(add)
                    held |= _ahead(add, limit)
                    cg["size"] = len(pts)
                else:
                    cur["geometry"] = copy.deepcopy(g)
                    self.ahead.pop(k, None)
                changed.add(k)
        ids = result.get("ids")
        if isinstance(ids, dict):
            alive = {f"{cls}/{i}" for cls, lst in ids.items() if isinstance(lst, list) for i in lst if isinstance(i, str)}
            for k in list(self.features):
                if k not in alive:
                    self.features.pop(k)
                    self.ahead.pop(k, None)
                    deleted.add(k)
        if full:
            deleted |= old - set(self.features)
            changed |= set(self.features)
        ts = result.get("timestamp")
        if isinstance(ts, (int, float)) and 0 < ts < 1e15:
            self.timestamp = int(ts)
        self.loaded = True
        return changed, deleted

    def folders(self) -> dict[str, str]:
        return {f["id"]: str((f.get("properties") or {}).get("title") or "")
                for k, f in self.features.items() if k.startswith("Folder/")}

    def operational_periods(self) -> dict[str, str]:
        return {f["id"]: str((f.get("properties") or {}).get("title") or "")
                for k, f in self.features.items() if k.startswith("OperationalPeriod/")}
