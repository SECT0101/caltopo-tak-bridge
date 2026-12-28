"""The whole bridge against the stand-in CalTopo and the test TAK receiver."""
import asyncio
import json
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from caltopo_tak_bridge.bridge import Bridge
from caltopo_tak_bridge.config import load_config
from caltopo_tak_bridge.secrets import SecretStore

from .sample_maps import maps

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(not shutil.which("openssl"), reason="needs openssl for test certificates")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
def setup(tmp_path):
    certs = tmp_path / "certs"
    subprocess.run(["bash", str(ROOT / "tools" / "make_test_certs.sh"), str(certs)], check=True, capture_output=True)
    tak_port, ct_port = free_port(), free_port()
    summary = tmp_path / "tak.json"
    rx = subprocess.Popen([sys.executable, str(ROOT / "tools" / "test_tak_receiver.py"), "--certs", str(certs),
                           "--port", str(tak_port), "--summary", str(summary)], stdout=subprocess.DEVNULL)
    cfg = {
        "site": "test",
        "caltopo": {"url": f"http://127.0.0.1:{ct_port}", "team_id": "TEAM1", "update_seconds": 2},
        "tak": {"host": "localhost", "port": tak_port, "ca_file": "certs/tak-ca.pem", "resend_seconds": 600,
                "channels": {"main": {"cert_file": "certs/caltopo.pem", "key_file": "certs/caltopo.key"},
                             "tracks": {"cert_file": "certs/caltopo-tracks.pem", "key_file": "certs/caltopo-tracks.key"}}},
        "defaults": {"tracks_channel": "tracks"},
        "maps": [{"id": "MAP01", "title": "Training search", "show": {"live_tracks": True}}],
        "logging": {"level": "INFO", "file": ""},
    }
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    import tools.mock_caltopo as mock  # noqa: E402
    SecretStore(tmp_path).set({"CALTOPO_CREDENTIAL_ID": mock.CRED_ID, "CALTOPO_CREDENTIAL_SECRET": mock.CRED_SECRET})
    yield tmp_path, ct_port, summary, mock
    rx.terminate()
    rx.wait()


async def _scenario(tmp_path, ct_port, summary, mock):
    from aiohttp import ClientSession, web
    app = mock.make_app(maps())
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", ct_port).start()
    await asyncio.sleep(1)       # receiver start-up
    b = Bridge(load_config(tmp_path / "config.yaml"))
    task = asyncio.create_task(b.run())

    async def picture(wait=7):
        await asyncio.sleep(wait)
        return json.loads(summary.read_text())["groups"]

    try:
        g = await picture()
        main, tracks = g["caltopo"]["items"], g["caltopo-tracks"]["items"]
        assert "CalTopo-MAP01-AS-12" in main and "CalTopo-MAP01-M-HELI" in main
        assert "CalTopo-MAP01-LT-1" in tracks and "CalTopo-MAP01-LT-1-trail" in tracks
        assert "CalTopo-MAP01-T-OLD" not in main and "CalTopo-MAP01-LT-OFF" not in tracks

        base = f"http://127.0.0.1:{ct_port}/test/MAP01"
        async with ClientSession() as s:
            await s.post(base + "/delete", json={"id": "M-HELI"})
            await s.post(base + "/move", json={"id": "LT-1", "lat": 36.2, "lon": -86.75})
            await s.post(base + "/add", json={"type": "Feature", "id": "M-NEW", "geometry": {"type": "Point", "coordinates": [-86.7, 36.1]},
                                               "properties": {"class": "Marker", "title": "New ICP", "marker-symbol": "point"}})
        g = await picture()
        main, tracks = g["caltopo"]["items"], g["caltopo-tracks"]["items"]
        assert "CalTopo-MAP01-M-HELI" not in main
        assert main["CalTopo-MAP01-M-NEW"]["callsign"] == "New ICP"
        assert abs(tracks["CalTopo-MAP01-LT-1"]["lat"] - 36.2) < 1e-6

        # Turn live tracks off and follow a second map, by editing the page's file while running.
        local = tmp_path / "config.local.yaml"
        local.write_text(yaml.safe_dump({"maps": [{"id": "MAP01", "title": "Training search"},
                                                  {"id": "MAP02", "title": "Knoxville exercise"}]}), encoding="utf-8")
        g = await picture(12)
        assert not g["caltopo-tracks"]["items"]
        assert "CalTopo-MAP02-X-1" in g["caltopo"]["items"]
        st = json.loads((tmp_path / "status.json").read_text())
        assert {m["id"]: m["state"] for m in st["maps"]} == {"MAP01": "ok", "MAP02": "ok"}
        assert app["store"].bad_signatures == 0
        assert not json.loads(summary.read_text())["errors"]

        # The setup page's Restart, Stop and Start buttons.
        (tmp_path / "bridge.restart").write_text("restart")
        await asyncio.sleep(4)
        assert not (tmp_path / "bridge.restart").exists()
        (tmp_path / "bridge.stopped").write_text("stopped")
        await asyncio.sleep(8)
        st = json.loads((tmp_path / "status.json").read_text())
        assert st["paused"] and not st["tak"] and not st["maps"]
        (tmp_path / "bridge.stopped").unlink()
        await asyncio.sleep(9)
        st = json.loads((tmp_path / "status.json").read_text())
        assert not st["paused"] and {m["id"]: m["state"] for m in st["maps"]} == {"MAP01": "ok", "MAP02": "ok"}
    finally:
        b.stopped.set()
        await asyncio.wait_for(task, 10)
        await runner.cleanup()


def test_end_to_end(setup):
    sys.path.insert(0, str(ROOT))
    asyncio.run(_scenario(*setup))


def test_wrong_secret_stops_the_bridge_and_nothing_restarts_it(setup):
    """CalTopo refusing the credential for every map stops the bridge the way the Stop button does, with the
    reason on the Status screen. The program keeps running, so neither Windows nor Docker's restart rule
    starts it again and tries the wrong secret over and over."""
    tmp_path, ct_port, summary, mock = setup
    SecretStore(tmp_path).set({"CALTOPO_CREDENTIAL_SECRET": "d3Jvbmc="})

    async def go():
        from aiohttp import web
        app = mock.make_app(maps())
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", ct_port).start()
        b = Bridge(load_config(tmp_path / "config.yaml"))
        task = asyncio.create_task(b.run())
        try:
            await asyncio.sleep(12)
            assert not task.done(), "the bridge must not exit, or Docker starts it again"
            st = json.loads((tmp_path / "status.json").read_text())
            assert st["paused"] and "refused" in st["paused_why"]
            asked = app["store"].bad_signatures
            await asyncio.sleep(8)
            assert app["store"].bad_signatures == asked, "nothing more is sent to CalTopo while stopped"
        finally:
            b.stopped.set()
            await asyncio.wait_for(task, 10)
            await runner.cleanup()
        return task.result()
    assert asyncio.run(go()) == 0
