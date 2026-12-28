import asyncio
import time

import yaml

from caltopo_tak_bridge.bridge import Bridge, MapWatcher
from caltopo_tak_bridge.caltopo import CalTopoError, CalTopoRefused
from caltopo_tak_bridge.config import load_config, map_settings

AREA = {"type": "Feature", "id": "AS1",
        "geometry": {"type": "Polygon", "coordinates": [[[-86.5, 36.0], [-86.4, 36.0], [-86.4, 36.1], [-86.5, 36.0]]]},
        "properties": {"class": "Assignment", "number": "12", "status": "INPROGRESS"}}


def _watch(tmp_path, error: Exception, seconds: float = 2.0) -> list[tuple[float, str]]:
    """CalTopo answers twice, then stops answering. Returns what went to TAK and when."""
    for n in ("c.pem", "c.key"):
        (tmp_path / n).write_text("x")
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({
        "tak": {"host": "tak.example.org", "channels": {"main": {"cert_file": "c.pem", "key_file": "c.key"}}},
        "maps": [{"id": "MAP01", "title": "Search"}]}), encoding="utf-8")
    cfg = load_config(tmp_path / "config.yaml")
    cfg["tak"]["resend_seconds"] = 0.3          # seconds here, two minutes in real use
    cfg["caltopo"]["update_seconds"] = 0.1
    cfg["backoff"]["steps_seconds"] = [0.5]
    b = Bridge(cfg)
    sent = []
    b.send = lambda ch, xml: sent.append((time.monotonic(), xml))
    calls = {"n": 0}

    class CalTopo:
        async def since(self, map_id, ts):
            calls["n"] += 1
            if calls["n"] > 2:
                raise error
            return {"timestamp": 1, "state": {"features": [AREA]}}

    b.caltopo = CalTopo()
    w = b.maps["MAP01"] = MapWatcher(b, map_settings(cfg, cfg["maps"][0]))

    async def run():
        w.start()
        await asyncio.sleep(seconds)
        await w.stop(remove=False)

    asyncio.run(run())
    assert calls["n"] > 2
    return sent


def test_the_map_stays_on_tak_while_caltopo_cant_be_reached(tmp_path):
    """Before: once CalTopo stopped answering, nothing more went to TAK, so ten minutes later (stale_minutes) every
    item from the map had faded out of TAK, though the README says items are sent again every two minutes."""
    sent = _watch(tmp_path, CalTopoError("no answer from CalTopo within 20 seconds"))
    assert all("A 12" in xml or "12 - In progress" in xml for _, xml in sent)
    start = sent[0][0]
    assert len([t for t, _ in sent if t - start > 0.4]) >= 2, [round(t - start, 2) for t, _ in sent]


def test_a_map_caltopo_refuses_still_fades(tmp_path):
    """A map CalTopo turns down (no longer shared, or deleted) isn't kept on TAK."""
    sent = _watch(tmp_path, CalTopoRefused("CalTopo refused this map"), seconds=1.0)
    assert len(sent) == 1
