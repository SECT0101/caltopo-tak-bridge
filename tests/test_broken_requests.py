"""Requests that are broken or cut off need no sign-in to send, so they must not fill the page's log."""
import asyncio
import json
import logging
import socket
import struct

import pytest
import yaml
from aiohttp.test_utils import TestClient, TestServer

from caltopo_tak_setup import auth
from caltopo_tak_setup import web as w

FORM = b"application/x-www-form-urlencoded"
MULTI = b"multipart/form-data; boundary=a"


def _post(ctype: bytes, body: bytes, length: int | None = None, extra: bytes = b"") -> bytes:
    return (b"POST /login HTTP/1.1\r\nHost: a\r\nContent-Type: " + ctype + b"\r\nContent-Length: "
            + str(len(body) if length is None else length).encode() + b"\r\n" + extra + b"\r\n" + body)


BROKEN = {
    "cut off": _post(FORM, b"pw=", 5000),
    "multipart cut off": _post(MULTI, b"--a\r\n", 5000),
    "not multipart": _post(MULTI, b"junk\r\n\r\n"),
    "no boundary": _post(b"multipart/form-data", b"x"),
    "field with no name": _post(MULTI, b"--a\r\n\r\nx\r\n--a--\r\n"),
    "unknown charset": _post(FORM + b"; charset=nonsense", b"pw=x"),
    "not utf-8": _post(FORM, b"pw=\xff\xfe"),
    "not gzip": _post(FORM, b"xx", None, b"Content-Encoding: gzip\r\n"),
    "bad header": b"GET /status HTTP/1.1\r\nHost: a\r\nCookie: \xff=\x01\r\n\r\n",
    "long header": b"GET / HTTP/1.1\r\nHost: a\r\nA: " + b"x" * 20000 + b"\r\n\r\n",
}


def _page(tmp_path):
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {"host": "x", "channels": {"main": {}}}}), encoding="utf-8")
    (tmp_path / "setup-page.json").write_text(json.dumps({"password_hash": auth.hash_password("correct horse 1")}))
    return w.Page(tmp_path / "config.yaml")


@pytest.mark.parametrize("name", BROKEN)
def test_a_broken_request_leaves_nothing_in_the_log(tmp_path, caplog, name):
    caplog.set_level(logging.INFO)

    async def go():
        async with TestServer(w.make_app(_page(tmp_path))) as server:
            reader, writer = await asyncio.open_connection(server.host, server.port)
            writer.write(BROKEN[name])
            await writer.drain()
            if "cut off" in name:
                await asyncio.sleep(0.2)
                # Dropped, not closed: the page sees the connection reset while it waits for the rest.
                writer.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            else:
                assert (await asyncio.wait_for(reader.readline(), 5)).split()[1] == b"400"
            writer.close()
            await asyncio.sleep(0.2)
            async with TestClient(server) as c:
                assert (await c.get("/health")).status == 200
    asyncio.run(go())
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING] == []


def test_a_full_disk_while_a_form_arrives_is_still_logged(tmp_path, caplog, monkeypatch):
    async def full(self):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(w.web.Request, "post", full)

    async def go():
        async with TestClient(TestServer(w.make_app(_page(tmp_path)))) as c:
            r = await c.post("/login", data={"pw": "x"})
            assert r.status == 500 and "disk is full" in await r.text()
    asyncio.run(go())
    assert "couldn't do POST /login" in caplog.text
