"""Throwaway stand-in for TAK Server's TLS streaming input (port 8089), for testing.

It is NOT TAK Server. It does what matters for the bridge test:
  * requires a client cert signed by the test CA (like TAK's 8089 with clientAuth),
  * uses the cert's name (CN) as the group, as a TAK Server would by its group setup,
  * reads the CoT stream, checks every message is well-formed CoT,
  * keeps the current picture per group (deletes remove items) and prints a summary.

  python tools/test_tak_receiver.py --certs certs --port 8089 --summary /tmp/tak-summary.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import ssl
import time
import xml.etree.ElementTree as ET
from collections import defaultdict

CN_GROUP: dict[str, str] = {}

picture: dict[str, dict[str, dict]] = defaultdict(dict)
counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
errors: list[str] = []


def handle(group: str, raw: bytes) -> None:
    try:
        ev = ET.fromstring(raw)
    except ET.ParseError as e:
        errors.append(f"{group}: bad XML {e}: {raw[:120]!r}")
        return
    if ev.tag != "event" or not ev.get("uid") or not ev.get("type") or ev.find("point") is None:
        errors.append(f"{group}: not CoT: {raw[:120]!r}")
        return
    t = ev.get("type")
    counts[group][t] += 1
    if t == "t-x-d-d":
        link = ev.find("detail/link")
        if link is not None:
            picture[group].pop(link.get("uid"), None)
        return
    if t == "t-x-c-t":          # a client's ping: TAK Server answers it, it is never shown
        return
    if t == "b-t-f":
        counts[group]["chat"] += 1
        return
    p = ev.find("point")
    contact = ev.find("detail/contact")
    remarks = ev.find("detail/remarks")
    link = ev.find("detail/link")
    picture[group][ev.get("uid")] = {
        "type": t,
        "callsign": contact.get("callsign") if contact is not None else None,
        "lat": float(p.get("lat")), "lon": float(p.get("lon")),
        "stale": ev.get("stale"),
        "remarks": (remarks.text or "") if remarks is not None else "",
        "link": link.get("uid") if link is not None else None,
        "at": time.time(),
    }


async def client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    cert = writer.get_extra_info("peercert") or {}
    cn = dict(x[0] for x in cert.get("subject", ())).get("commonName", "?")
    group = CN_GROUP.get(cn, cn)
    print(f"connect: CN={cn} -> group {group}", flush=True)
    buf = b""
    try:
        while True:
            chunk = await reader.read(65536)
            if not chunk:
                break
            buf += chunk
            while b"</event>" in buf:
                msg, buf = buf.split(b"</event>", 1)
                msg = msg.strip() + b"</event>"
                start = msg.find(b"<event")
                handle(group, msg[start:])
    finally:
        print(f"disconnect: {group}", flush=True)
        writer.close()


def summary() -> dict:
    return {
        "groups": {g: {"live_items": len(items), "by_type": dict(counts[g]),
                       "items": items} for g, items in picture.items()},
        "message_counts": {g: dict(c) for g, c in counts.items()},
        "errors": errors[:50],
    }


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--certs", default="certs")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8089)
    ap.add_argument("--summary", default="")
    a = ap.parse_args()
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH, cafile=f"{a.certs}/tak-ca.pem")
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_cert_chain(f"{a.certs}/takserver.pem", f"{a.certs}/takserver.key")
    srv = await asyncio.start_server(client, a.host, a.port, ssl=ctx)
    print(f"test TAK receiver listening on {a.host}:{a.port} (TLS, client cert required)", flush=True)
    async with srv:
        while True:
            await asyncio.sleep(5)
            if a.summary:
                with open(a.summary, "w") as f:
                    json.dump(summary(), f, indent=1)


if __name__ == "__main__":
    asyncio.run(main())
