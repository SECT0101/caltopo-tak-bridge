"""The twenty-fifth review: a send-only map's items went to TAK when its settings changed, and print-cot stopped
with a Python error on a missing or wrong file."""
import asyncio

import yaml

from caltopo_tak_bridge import __main__ as cli
from caltopo_tak_bridge.bridge import Bridge, MapWatcher
from caltopo_tak_bridge.config import load_config, map_settings


def _write(folder, title, direction="send"):
    (folder / "config.yaml").write_text(yaml.safe_dump({
        "tak": {"host": "tak.example.org", "channels": {"main": {"cert_file": "c.pem", "key_file": "c.key"}}},
        "maps": [{"id": "MAP01", "title": title, "direction": direction}]}), encoding="utf-8")


def test_a_send_only_map_stays_off_tak_when_its_settings_change(tmp_path):
    """Before: changing anything about a send-only map (its name, its folder for TAK items, ticking "send TAK
    items") sent its CalTopo items to TAK, where they stayed until they timed out and came back on every reconnect."""
    for n in ("c.pem", "c.key"):
        (tmp_path / n).write_text("x")
    _write(tmp_path, "Search")
    cfg = load_config(tmp_path / "config.yaml")
    b = Bridge(cfg)
    sent = []
    b.send = lambda ch, xml: sent.append(xml)
    w = b.maps["MAP01"] = MapWatcher(b, map_settings(cfg, cfg["maps"][0]))
    w.cache.apply({"timestamp": 1, "state": {"features": [{
        "type": "Feature", "id": "M1", "geometry": {"type": "Point", "coordinates": [-86.5, 36.0]},
        "properties": {"class": "Marker", "title": "Command post"}}]}}, full=True)
    _write(tmp_path, "Search, renamed")
    b.cfg = load_config(tmp_path / "config.yaml")
    asyncio.run(b.sync_maps())
    assert sent == []
    assert w.current == {}                  # so a TAK reconnect doesn't send them either

    # A map that does go to TAK still gets the new settings straight away.
    _write(tmp_path, "Search", direction="both")
    b2 = Bridge(load_config(tmp_path / "config.yaml"))
    b2.send = lambda ch, xml: sent.append(xml)
    w2 = b2.maps["MAP01"] = MapWatcher(b2, map_settings(b2.cfg, b2.cfg["maps"][0]))
    w2.cache.apply({"timestamp": 1, "state": {"features": [{
        "type": "Feature", "id": "M1", "geometry": {"type": "Point", "coordinates": [-86.5, 36.0]},
        "properties": {"class": "Marker", "title": "Command post"}}]}}, full=True)
    _write(tmp_path, "Search, renamed", direction="both")
    b2.cfg = load_config(tmp_path / "config.yaml")
    asyncio.run(b2.sync_maps())
    assert any("Command post" in x for x in sent)


def test_print_cot_says_what_is_wrong_with_its_file(tmp_path, capsys):
    """Before: a missing file, or one that isn't a saved map, stopped print-cot with a Python error."""
    (tmp_path / "config.yaml").write_text("tak:\n  host: tak.example.org\nmaps: []\n", encoding="utf-8")
    (tmp_path / "list.json").write_text("[1, 2]", encoding="utf-8")
    cfg_path = str(tmp_path / "config.yaml")
    assert cli.main(["print-cot", "-c", cfg_path, str(tmp_path / "missing.json")]) == 1
    assert "Couldn't read" in capsys.readouterr().err
    assert cli.main(["print-cot", "-c", cfg_path, str(tmp_path / "list.json")]) == 1
    assert "isn't a saved CalTopo map" in capsys.readouterr().err
