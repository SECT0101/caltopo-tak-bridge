"""The twenty-second review: many sign-in tries sent at once all got past the lock-out."""
import asyncio
import json

import yaml
from aiohttp.test_utils import TestServer

from caltopo_tak_setup import auth
from caltopo_tak_setup import web as w


def test_many_tries_sent_at_once_still_stop_after_five(tmp_path):
    """Before: the lock-out was checked before the form had arrived. Someone who sent the start of many sign-in
    tries at once, and the passwords a moment later, got every one of them checked: 12 here, thousands in
    practice, instead of 5 every 15 minutes."""
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {"host": "tak.example.org"}}), encoding="utf-8")
    (tmp_path / "setup-page.json").write_text(json.dumps({"password_hash": auth.hash_password("correct horse 1")}))
    page = w.Page(tmp_path / "config.yaml")

    async def go():
        async with TestServer(w.make_app(page)) as srv:
            conns = []
            for i in range(12):
                body = f"pw=guess-number-{i:02d}".encode()
                r, wr = await asyncio.open_connection(srv.host, srv.port)
                wr.write((f"POST /login HTTP/1.1\r\nHost: {srv.host}:{srv.port}\r\n"
                          "Content-Type: application/x-www-form-urlencoded\r\n"
                          f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode())
                await wr.drain()
                conns.append((r, wr, body))
            await asyncio.sleep(0.3)            # every try is now waiting for its password
            for _, wr, body in conns:
                wr.write(body)
                await wr.drain()
            out = [(await r.read()).decode(errors="replace") for r, _, _ in conns]
            for _, wr, _ in conns:
                wr.close()
            return out

    out = asyncio.run(go())
    checked = sum("That password isn" in o for o in out)
    refused = sum("Too many tries" in o or "Too many people" in o for o in out)
    # Never more than five checked. (Since the thirty-ninth review only one try per address waits its turn, so
    # tries sent together from one address get a single check and the rest are turned away.)
    assert 1 <= checked <= auth.FAILS_ALLOWED
    assert refused == 12 - checked
