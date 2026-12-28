"""The fifteenth review: what a five-minute run with Stop, Start, Restart and dropped TAK connections
turned up, a made-up sign-in form, and callsigns that can't be made into a locator ID."""
import asyncio
import gc
import io
import json
import logging
import subprocess
import time

import aiohttp
import pytest
import yaml
from aiohttp.test_utils import TestClient, TestServer

from caltopo_tak_bridge import positions
from caltopo_tak_bridge.caltopo import CalTopoClient, CalTopoError
from caltopo_tak_bridge.config import DEFAULTS, map_settings, merge
from caltopo_tak_bridge.fromtak import FromTak
from caltopo_tak_setup import auth
from caltopo_tak_setup.web import Page, _checks, make_app

from .test_fromtak import marker
from .test_outages import ROOT, _conn, _server_ctx, needs_openssl


@pytest.fixture()
def certs(tmp_path):
    out = tmp_path / "certs"
    subprocess.run(["bash", str(ROOT / "tools" / "make_test_certs.sh"), str(out)], check=True, capture_output=True)
    return out


@needs_openssl
def test_stop_and_restart_leave_no_task_behind(certs, caplog):
    """Before: every Stop, Start, Restart or settings change left a task waiting on the send queue, and the
    log said "ERROR asyncio Task was destroyed but it is pending!" each time."""
    async def go():
        async def handle(reader, writer):
            while await reader.read(65536):
                pass

        server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=_server_ctx(certs))
        port = server.sockets[0].getsockname()[1]
        c = _conn(certs, port, [])
        c.start()
        try:
            await asyncio.wait_for(c.connected.wait(), 5)
            await asyncio.sleep(0.2)
        finally:
            await c.stop()
            server.close()
        await asyncio.sleep(0.1)
        return [t for t in asyncio.all_tasks() if "Queue.get" in repr(t)]
    with caplog.at_level(logging.ERROR, logger="asyncio"):
        left = asyncio.run(go())
        gc.collect()
    assert not left
    assert "destroyed but it is pending" not in caplog.text


@needs_openssl
def test_a_message_taken_as_the_connection_drops_is_sent_on_the_next_one(certs):
    """Before: a message taken off the queue just as TAK Server dropped the connection was lost. Resending
    the picture after reconnecting covers items, but not a delete, so a deleted item stayed on TAK."""
    async def go():
        got: list[bytes] = []
        first = asyncio.Event()

        async def handle(reader, writer):
            if not first.is_set():
                first.set()
                writer.close()                  # drop the first connection straight away
                return
            while data := await reader.read(65536):
                got.append(data)

        server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=_server_ctx(certs))
        port = server.sockets[0].getsockname()[1]
        c = _conn(certs, port, [], steps=(0.05,), max_failures=10)
        c.send('<event uid="DELETE-ME" type="t-x-d-d"/>')
        c.start()
        try:
            for _ in range(100):
                if b"DELETE-ME" in b"".join(got):
                    break
                await asyncio.sleep(0.05)
        finally:
            await c.stop()
            server.close()
        return b"".join(got), c.carry
    data, carry = asyncio.run(go())
    assert b"DELETE-ME" in data and carry is None


def test_items_from_tak_wait_when_stop_is_pressed_halfway(tmp_path):
    """Before: pressing Stop while items drawn in TAK were being written dropped the rest of that round,
    with an "unexpected problem" traceback for each one in the log."""
    cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}}})
    cfg["maps"] = [{"id": "MAP01", "title": "T", "send_tak_items": True, "tak_items_folder": ""}]
    ft = FromTak(cfg, tmp_path)

    class Client:
        signed, closed = True, False
        calls = 0

        async def request(self, *a, **k):
            Client.calls += 1
            ft.client = None                    # Stop pressed while this one is on its way
            return {"id": f"F{Client.calls}"}

    async def go():
        ft.start()
        await asyncio.sleep(2.5)
        await ft.stop()

    ft.maps = [map_settings(cfg, m) for m in cfg["maps"]]
    ft.client = Client()
    for i in range(4):
        ft.on_cot("main", marker(uid=f"M-{i}"))
    asyncio.run(go())
    assert Client.calls == 1
    assert sorted(ft.pending) == ["M-1", "M-2", "M-3"]          # waiting for Start, not lost
    assert ft.stats["failed"] == 0 and not ft.errors and ft.backoff.failures == 0


def test_a_closed_caltopo_client_opens_no_new_connection():
    """Before: a request still on its way when Stop or Restart closed the CalTopo client opened a new
    connection that nothing closed again."""
    async def go():
        c = CalTopoClient("http://127.0.0.1:9")
        await c.close()
        with pytest.raises(CalTopoError):
            await c.request("GET", "/api/v1/map/MAP01/since/0")
        return c._session
    assert asyncio.run(go()) is None


def _page(tmp_path):
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {"host": "x", "channels": {"main": {}}}}), encoding="utf-8")
    (tmp_path / "setup-page.json").write_text(json.dumps({"password_hash": auth.hash_password("correct horse 1")}))
    return Page(tmp_path / "config.yaml")


def test_a_file_sent_as_the_password_is_a_wrong_password_not_a_crash(tmp_path):
    """Before: anyone could post a file where the password goes and get a server error, with a traceback in
    the page's log each time."""
    async def go():
        async with TestClient(TestServer(make_app(_page(tmp_path)))) as c:
            fd = aiohttp.FormData()
            fd.add_field("pw", io.BytesIO(b"correct horse 1"), filename="pw.txt")
            r = await c.post("/login", data=fd, allow_redirects=False)
            return r.status, await r.text()
    status, text = asyncio.run(go())
    assert status == 200 and "That password isn&#x27;t right" in text or "That password isn" in text


def test_a_callsign_with_no_letters_a_to_z_is_explained(caplog):
    """Before: a callsign in another alphabet, or all symbols, was never sent, and the To CalTopo screen
    showed it as "waiting" with a locator ID of just the connect key."""
    cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}},
                           "to_caltopo": {"enabled": True, "connect_key": "TAKAB12"}})
    s = positions.PositionSender(cfg)
    for uid, cs in (("A", "Альфа"), ("B", "Bravo 2")):
        s.on_cot("main", f'<event version="2.0" uid="{uid}" type="a-f-G-U-C" how="m-g"><point lat="36.1" lon="-86"/>'
                         f'<detail><contact callsign="{cs}"/><__group name="Cyan"/></detail></event>')
    with caplog.at_level(logging.WARNING):
        s.due(time.time() + 30)
        s.due(time.time() + 60)
    assert caplog.text.count("Альфа can't be sent to CalTopo") == 1
    st = s.status({})
    alpha = next(u for u in st["users"] if u["callsign"] == "Альфа")
    assert alpha["no_id"] and alpha["locator"] == ""
    html = _checks(cfg["to_caltopo"], {"tak": {}}, st)
    assert "no letters A to Z or digits" in html and "<code>TAKAB12-</code>" not in html
