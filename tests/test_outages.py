"""What the bridge does when TAK Server or CalTopo misbehaves: dropped connections, a server that
stops reading, CalTopo down while items wait to be written."""
import asyncio
import shutil
import ssl
import subprocess
import time
from pathlib import Path

import pytest

from caltopo_tak_bridge import tak as takmod
from caltopo_tak_bridge.caltopo import CalTopoError
from caltopo_tak_bridge.config import DEFAULTS, map_settings, merge
from caltopo_tak_bridge.fromtak import FromTak

from .test_fromtak import marker

ROOT = Path(__file__).resolve().parent.parent
needs_openssl = pytest.mark.skipif(not shutil.which("openssl"), reason="needs openssl for test certificates")


@pytest.fixture()
def certs(tmp_path):
    out = tmp_path / "certs"
    subprocess.run(["bash", str(ROOT / "tools" / "make_test_certs.sh"), str(out)], check=True, capture_output=True)
    return out


def _server_ctx(certs: Path) -> ssl.SSLContext:
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH, cafile=str(certs / "tak-ca.pem"))
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_cert_chain(str(certs / "takserver.pem"), str(certs / "takserver.key"))
    return ctx


def _conn(certs: Path, port: int, gave_up: list, steps=(0.05,), max_failures=4) -> takmod.TakConnection:
    cfg = {"tak": {"host": "localhost", "port": port, "ca_file": str(certs / "tak-ca.pem"),
                   "channels": {"main": {"cert_file": str(certs / "caltopo.pem"), "key_file": str(certs / "caltopo.key")}}},
           "logging": {}, "backoff": {"steps_seconds": list(steps), "max_consecutive_failures": max_failures}}

    async def on_give_up(why):
        gave_up.append(why)
    return takmod.TakConnection("main", cfg, on_give_up)


@needs_openssl
def test_server_that_drops_every_connection_counts_as_failures(certs):
    """Before: each connect wiped the failure count, so a server that took the connection and dropped it
    straight away was tried every 5 seconds forever. Now the waits grow and the bridge gives up."""
    async def go():
        connects = []

        async def handle(reader, writer):
            connects.append(time.monotonic())
            writer.close()

        server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=_server_ctx(certs))
        port = server.sockets[0].getsockname()[1]
        gave_up: list = []
        c = _conn(certs, port, gave_up)
        c.start()
        try:
            for _ in range(200):
                if gave_up:
                    break
                await asyncio.sleep(0.05)
        finally:
            await c.stop()
            server.close()
        return connects, gave_up
    connects, gave_up = asyncio.run(go())
    assert gave_up and "4 failures in a row" in gave_up[0]
    assert len(connects) >= 3


@needs_openssl
def test_server_that_stops_reading_is_noticed(certs, monkeypatch):
    """Before: a server that kept the connection open but stopped taking data left the bridge waiting
    forever, showing "connected" while nothing reached TAK. Now it reconnects."""
    monkeypatch.setattr(takmod, "WRITE_SECONDS", 1)

    async def go():
        hold = asyncio.Event()

        async def handle(reader, writer):
            await hold.wait()          # never reads
            writer.close()

        server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=_server_ctx(certs))
        port = server.sockets[0].getsockname()[1]
        gave_up: list = []
        c = _conn(certs, port, gave_up, steps=(30,), max_failures=10)
        big = "<event>" + "x" * 100_000 + "</event>"
        for _ in range(400):
            c.send(big)
        c.start()
        try:
            for _ in range(300):
                if c.backoff.failures:
                    break
                await asyncio.sleep(0.05)
        finally:
            hold.set()
            await c.stop()
            server.close()
        return c.backoff.failures
    assert asyncio.run(go()) == 1


def test_full_queue_is_reported_once(caplog):
    cfg = {"tak": {"host": "x", "port": 1, "ca_file": "", "channels": {"main": {}}}, "logging": {},
           "backoff": {"steps_seconds": [5], "max_consecutive_failures": 3}}
    c = takmod.TakConnection("main", cfg, None)
    c.queue = asyncio.Queue(maxsize=3)
    with caplog.at_level("ERROR", logger="tak"):
        for _ in range(50):
            c.send("<event/>")
    assert c.dropped == 47
    assert len([r for r in caplog.records if "dropped" in r.getMessage()]) == 1


def test_items_wait_without_a_timeout_each_while_caltopo_is_down(tmp_path):
    """Before: with CalTopo down, every waiting item sat through its own 20-second time-out on every round."""
    class DownClient:
        signed = True
        calls = 0

        async def request(self, *a, **k):
            DownClient.calls += 1
            raise CalTopoError("TimeoutError")

        async def since(self, *a, **k):
            DownClient.calls += 1
            raise CalTopoError("TimeoutError")

    async def go():
        cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}},
                               "backoff": {"steps_seconds": [60], "max_consecutive_failures": 5}})
        cfg["maps"] = [{"id": "MAP01", "title": "T", "send_tak_items": True}]
        ft = FromTak(cfg, tmp_path)
        ft.maps = [map_settings(cfg, m) for m in cfg["maps"]]
        ft.client = DownClient()
        for i in range(5):
            ft.on_cot("main", marker(uid=f"M-{i}"))
        ft.start()
        await asyncio.sleep(2.5)
        await ft.stop()
        return ft
    ft = asyncio.run(go())
    assert DownClient.calls == 1                 # one try, then the rest wait for the back-off
    assert sorted(ft.pending) == [f"M-{i}" for i in range(5)]
    assert ft.backoff.failures == 1
