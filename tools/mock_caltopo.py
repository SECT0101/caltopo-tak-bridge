"""A stand-in for CalTopo, for testing the bridge without the real thing.

It is NOT CalTopo. It answers the requests the bridge makes, the way CalTopo does:
  GET /api/v1/acct/<team>/since/0       the team's maps
  GET /api/v1/map/<map>/since/<time>    what changed on a map since a time
and checks every request's signature against a test credential.

Changes can be made while it runs, to see the bridge follow them:
  POST /test/<map>/add      body: a CalTopo feature (JSON)
  POST /test/<map>/move     body: {"id": ..., "lat": ..., "lon": ...}   adds a point to a live track
  POST /test/<map>/delete   body: {"id": ...}

  python tests/sample_maps.py maps.json        (writes the made-up maps the tests use)
  python tools/mock_caltopo.py --port 8765 --data maps.json
"""
from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import hmac
import json
import time

from aiohttp import web

TEAM = "TEAM1"
CRED_ID = "TESTCRED"
CRED_SECRET = base64.b64encode(b"test-secret-not-real-0123456789").decode()


def now_ms() -> int:
    return int(time.time() * 1000)


class Store:
    def __init__(self, maps: dict[str, dict]):
        # map id -> {"title":..., "features": {id: feature}, "changed": {id: ms}, "deleted_at": ms}
        self.maps = {}
        for mid, m in maps.items():
            t = now_ms()
            self.maps[mid] = {"title": m["title"], "features": {f["id"]: f for f in m["features"]},
                              "changed": {f["id"]: t for f in m["features"]}, "ids_changed": t}
        self.requests = 0
        self.writes: list[tuple] = []
        self.reports: list[tuple[str, str, float, float]] = []
        self.bad_signatures = 0

    def ids(self, m: dict) -> dict:
        out: dict[str, list] = {}
        for f in m["features"].values():
            out.setdefault(f["properties"]["class"], []).append(f["id"])
        return out


def check_signature(req: web.Request, store: Store) -> None:
    q = req.query
    if req.app["open"] and "signature" not in q:
        return
    if req.method == "POST":
        q = req["form"]
    exp = q.get("expires", "")
    data = f"{req.method} {req.path}\n{exp}\n" + (q.get("json", "") if req.method == "POST" else "")
    want = base64.b64encode(hmac.new(base64.b64decode(CRED_SECRET), data.encode(), hashlib.sha256).digest()).decode()
    if q.get("id") != CRED_ID or not hmac.compare_digest(q.get("signature", ""), want) or int(exp or 0) < now_ms():
        store.bad_signatures += 1
        raise web.HTTPUnauthorized(text=json.dumps({"status": "error", "message": "invalid signature"}))


async def account(req: web.Request) -> web.Response:
    store: Store = req.app["store"]
    check_signature(req, store)
    if req.match_info["team"] != TEAM:
        raise web.HTTPForbidden(text="not your team")
    feats = [{"type": "Feature", "id": "FOLDER1", "properties": {"class": "UserFolder", "title": "Training", "accountId": TEAM}}]
    for mid, m in store.maps.items():
        feats.append({"type": "Feature", "id": mid, "properties": {"class": "CollaborativeMap", "title": m["title"],
                      "accountId": TEAM, "updated": max(m["changed"].values(), default=0), "folderId": "FOLDER1"}})
    return web.json_response({"status": "ok", "result": {"accounts": [], "features": feats, "rels": [], "timestamp": now_ms()}})


async def since(req: web.Request) -> web.Response:
    store: Store = req.app["store"]
    check_signature(req, store)
    store.requests += 1
    m = store.maps.get(req.match_info["map"])
    if m is None:
        raise web.HTTPNotFound()
    ts = int(req.match_info["ts"])
    feats = [copy.deepcopy(f) for fid, f in m["features"].items() if m["changed"].get(fid, 0) > ts]
    res = {"timestamp": now_ms(), "state": {"type": "FeatureCollection", "features": feats}}
    if ts == 0 or m["ids_changed"] > ts:
        res["ids"] = store.ids(m)
    return web.json_response({"status": "ok", "result": res})


async def test_add(req: web.Request) -> web.Response:
    m = req.app["store"].maps[req.match_info["map"]]
    f = await req.json()
    new = f["id"] not in m["features"]
    m["features"][f["id"]] = f
    m["changed"][f["id"]] = now_ms()
    if new:
        m["ids_changed"] = now_ms()
    return web.json_response({"ok": True})


async def test_move(req: web.Request) -> web.Response:
    m = req.app["store"].maps[req.match_info["map"]]
    b = await req.json()
    f = m["features"][b["id"]]
    f["geometry"]["coordinates"].append([b["lon"], b["lat"], 0, now_ms()])
    m["changed"][b["id"]] = now_ms()
    return web.json_response({"ok": True})


async def test_delete(req: web.Request) -> web.Response:
    m = req.app["store"].maps[req.match_info["map"]]
    b = await req.json()
    m["features"].pop(b["id"], None)
    m["ids_changed"] = now_ms()
    return web.json_response({"ok": True})


async def position_report(req: web.Request) -> web.Response:
    """CalTopo's custom tracker link: no sign-in; feeds any live track with deviceId FLEET:<key>-<id>."""
    store: Store = req.app["store"]
    key, q = req.match_info["key"], req.query
    lat, lng = float(q["lat"]), float(q["lng"])
    store.reports.append((key, q["id"], lat, lng))
    dev = f"FLEET:{key}-{q['id']}".upper()
    for m in store.maps.values():
        for fid, f in m["features"].items():
            if str(f["properties"].get("deviceId", "")).upper() == dev:
                f["geometry"]["coordinates"].append([lng, lat, 0, now_ms()])
                m["changed"][fid] = now_ms()
    return web.json_response({"status": "ok", "result": {}, "timestamp": now_ms()})


async def write(req: web.Request) -> web.Response:
    """Add, change or delete one item, the way CalTopo's map API does (signed requests only)."""
    store: Store = req.app["store"]
    if req.method == "POST":
        req["form"] = await req.post()
    if "signature" not in (req["form"] if req.method == "POST" else req.query):
        raise web.HTTPUnauthorized(text=json.dumps({"code": 401, "message": "User not logged in", "status": "error"}))
    check_signature(req, store)
    m = store.maps.get(req.match_info["map"])
    if m is None:
        raise web.HTTPNotFound()
    cls, fid = req.match_info["cls"], req.match_info.get("fid")
    store.writes.append((req.method, cls, fid))
    if req.method == "DELETE":
        if fid not in m["features"]:
            raise web.HTTPNotFound()
        m["features"].pop(fid)
        m["ids_changed"] = now_ms()
        return web.json_response({"status": "ok", "result": {}, "timestamp": now_ms()})
    f = json.loads(req["form"]["json"])
    new = fid is None
    fid = fid or f"F{len(store.writes):04d}"
    if not new and fid not in m["features"]:
        raise web.HTTPNotFound()
    f["id"] = fid
    f.setdefault("properties", {})["class"] = cls
    f.setdefault("geometry", None)
    m["features"][fid] = f
    m["changed"][fid] = now_ms()
    if new:
        m["ids_changed"] = now_ms()
    return web.json_response({"status": "ok", "result": f, "timestamp": now_ms()})


async def activate(req: web.Request) -> web.Response:
    """CalTopo's device sign-in: a one-time code (here always ABCD1234) for the stand-in credential."""
    if req.query.get("code") != "ABCD1234":
        raise web.HTTPNotFound()
    return web.json_response({"code": CRED_ID, "account": {"id": TEAM, "type": "Feature",
                              "properties": {"class": "UserAccount"}}, "key": CRED_SECRET})


async def test_stats(req: web.Request) -> web.Response:
    s = req.app["store"]
    return web.json_response({"requests": s.requests, "bad_signatures": s.bad_signatures, "reports": s.reports})


def make_app(maps: dict[str, dict], allow_unsigned: bool = False) -> web.Application:
    app = web.Application()
    app["store"] = Store(maps)
    app["open"] = allow_unsigned
    app.router.add_get("/api/v1/acct/{team}/since/{ts}", account)
    app.router.add_get("/api/v1/map/{map}/since/{ts}", since)
    app.router.add_get("/api/v1/position/report/{key}", position_report)
    app.router.add_get("/api/v1/activate", activate)
    app.router.add_post("/api/v1/map/{map}/{cls}", write)
    app.router.add_post("/api/v1/map/{map}/{cls}/{fid}", write)
    app.router.add_delete("/api/v1/map/{map}/{cls}/{fid}", write)
    app.router.add_post("/test/{map}/add", test_add)
    app.router.add_post("/test/{map}/move", test_move)
    app.router.add_post("/test/{map}/delete", test_delete)
    app.router.add_get("/test/stats", test_stats)
    return app


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--data", required=True, help='JSON: {"<map id>": {"title": ..., "features": [...]}}')
    ap.add_argument("--allow-unsigned", action="store_true", help="also answer requests with no credential, like a public map")
    a = ap.parse_args()
    web.run_app(make_app(json.load(open(a.data, encoding="utf-8")), a.allow_unsigned), host="127.0.0.1", port=a.port)


if __name__ == "__main__":
    main()
