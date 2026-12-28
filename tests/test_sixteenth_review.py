"""The sixteenth review: thousands of random and broken TAK messages and CalTopo map answers, the Windows
installer read with real PowerShell, settings from older versions, and the infra-TAK module."""
import random
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest
import yaml

from caltopo_tak_bridge import cot, fromtak, mapping, positions
from caltopo_tak_bridge.caltopo import CalTopoError, MapCache
from caltopo_tak_bridge.config import DEFAULTS, load_config, map_settings, merge
from caltopo_tak_setup import __main__ as setup_main
from caltopo_tak_setup import auth

from .sample_maps import maps

ROOT = Path(__file__).resolve().parent.parent
PS1 = ROOT / "deploy" / "windows" / "CaltopoBridge.ps1"


def _mapper(**ms):
    cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}}})
    return mapping.Mapper(cfg, map_settings(cfg, {"id": "MAP01", "title": "T", **ms}))


def _cache(*features):
    c = MapCache("MAP01")
    c.apply({"timestamp": int(time.time() * 1000), "state": {"features": list(features)}}, full=True)
    return c


def test_an_odd_updated_time_doesnt_hide_an_item():
    """Before: with "Leave out items older than" set, a CalTopo item whose "updated" wasn't a whole number
    was left out of TAK altogether."""
    f = {"type": "Feature", "id": "M-1", "geometry": {"type": "Point", "coordinates": [-86.7, 36.1]},
         "properties": {"class": "Marker", "title": "Staging", "updated": f"{time.time() * 1000:.1f}"}}
    assert len(_mapper(max_age_hours=1).items(_cache(f))) == 1
    f["properties"]["updated"] = "not a time"
    assert len(_mapper(max_age_hours=1).items(_cache(f))) == 1


def test_an_assignment_with_number_fields_still_shows():
    """Before: an assignment whose frequency or priority came as a number, not text, was left out of TAK."""
    f = next(f for f in maps()["MAP01"]["features"] if f["id"] == "AS-12")
    f["properties"].update(primaryFrequency=155.16, secondaryFrequency=0, priority=1)
    items = _mapper().items(_cache(f))
    assert len(items) == 1
    xml = next(iter(items.values())).xml
    assert "Frequencies: 155.16" in xml and "Priority: 1" in xml


def test_random_broken_tak_messages_and_map_answers_never_stop_the_bridge(tmp_path):
    """A small, fixed copy of the review's fuzzing: no exception gets out of the parts that read what TAK
    Server and CalTopo send, and everything that comes out is usable."""
    rnd = random.Random(16)
    odd = [None, "", "abc", "nan", "inf", "1e309", -1, 0, 1e20, True, [], {}, [1], "\x00", "𝕏", "36,1"]
    t = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() + 60))
    seed = (f'<event version="2.0" uid="M-1" type="a-u-G" how="h-g-i-g-o" time="{t}" start="{t}" stale="{t}">'
            '<point lat="36.1" lon="-86.7" hae="0" ce="9" le="9"/><detail><contact callsign="Clue"/>'
            '<link uid="ANDROID-1" type="a-f-G-U-C" parent_callsign="Alpha 1" relation="p-p"/>'
            '<color argb="-65536"/><__group name="Cyan"/></detail></event>')
    cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}}, "to_caltopo": {"enabled": True}})
    cfg["maps"] = [{"id": "MAP01", "title": "T", "send_tak_items": True}]
    ft = fromtak.FromTak(cfg, tmp_path)
    ft.maps = [map_settings(cfg, m) for m in cfg["maps"]]
    ps = positions.PositionSender(cfg)
    for _ in range(400):
        s = list(seed)
        for _ in range(rnd.randint(1, 5)):
            s.insert(rnd.randrange(len(s)), rnd.choice(list('<>"&=/ ,.-09e') + ["</detail>", 'lat="nan"', "\x00"]))
        x = "".join(s)
        pli = positions.parse_pli(x)
        if pli:
            assert -90 <= pli.lat <= 90 and -180 <= pli.lon <= 180
        fromtak.parse(x)
        ft.on_cot("main", x)
        ps.on_cot("main", x)

    def mutate(o):
        if isinstance(o, dict):
            return {k: (rnd.choice(odd) if rnd.random() < 0.08 else mutate(v)) for k, v in o.items()}
        if isinstance(o, list):
            return [rnd.choice(odd) if rnd.random() < 0.05 else mutate(v) for v in o]
        return o
    base = maps()["MAP01"]["features"]
    for _ in range(150):
        cache = MapCache("MAP01")
        try:
            cache.apply(mutate({"timestamp": 1, "state": {"features": list(base)}}), full=True)
        except CalTopoError:
            continue
        for it in _mapper(show={"live_tracks": True}).items(cache).values():
            ev = cot.parse(it.xml)
            pt = ev.find("point")
            assert abs(float(pt.get("lat"))) <= 90 and abs(float(pt.get("lon"))) <= 180


def test_windows_installs_the_checked_versions():
    """Before: Windows installed whatever versions were newest on the day, unchecked, while Docker installed
    exact versions checked against their hashes. Now both use requirements.lock."""
    text = PS1.read_text(encoding="utf-8")
    installs = [ln for ln in text.splitlines() if re.search(r"-m pip install", ln) and not ln.lstrip().startswith("#")]
    assert installs and all("--require-hashes" in ln and "requirements.lock" in ln for ln in installs)


@pytest.mark.skipif(not shutil.which("pwsh"), reason="needs PowerShell to read the Windows script")
def test_the_windows_script_has_no_syntax_errors():
    cmd = ("$e=$null;$t=$null;[void][System.Management.Automation.Language.Parser]::ParseFile("
           f"'{PS1}',[ref]$t,[ref]$e);$e.Count")
    out = subprocess.run(["pwsh", "-NoProfile", "-Command", cmd], capture_output=True, text=True, timeout=120)
    assert out.stdout.strip() == "0", out.stdout + out.stderr


def test_set_password_says_when_the_env_hash_wins(tmp_path, monkeypatch, capsys):
    """Before: with SETUP_PASSWORD_HASH set, set-password said "Saved", but the hash in .env still won, so
    the new password never worked."""
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {"host": "x", "channels": {"main": {}}}}))
    monkeypatch.setenv("SETUP_PASSWORD_HASH", auth.hash_password("from the installer 1"))
    monkeypatch.setattr(setup_main, "_ask_password", lambda a: pytest.fail("must not ask"))
    assert setup_main.main(["set-password", "-c", str(tmp_path / "config.yaml")]) == 1
    assert "SETUP_PASSWORD_HASH is set" in capsys.readouterr().out
    assert not (tmp_path / "setup-page.json").exists()
    monkeypatch.delenv("SETUP_PASSWORD_HASH")
    monkeypatch.setattr(setup_main, "_ask_password", lambda a: "a new password 1")
    assert setup_main.main(["set-password", "-c", str(tmp_path / "config.yaml")]) == 0


@pytest.mark.parametrize("commit_example", ["stage 1", "now"])
def test_settings_from_older_versions_still_load(tmp_path, commit_example):
    """A config.yaml made from an older version's example (as -Setup does) still loads after an update."""
    if commit_example == "stage 1":
        if not shutil.which("git"):
            pytest.skip("git isn't installed here")     # tests run from a downloaded zip, or in a bare container
        r = subprocess.run(["git", "-C", str(ROOT), "show", "4b72a8e:config.example.yaml"], capture_output=True, text=True)
        if r.returncode != 0:
            pytest.skip("the repository's history isn't here")
        text = r.stdout
    else:
        text = (ROOT / "config.example.yaml").read_text(encoding="utf-8")
    c = yaml.safe_load(text)
    c["tak"]["host"] = "tak.example.org"
    c["maps"] = [{"id": "MAP0001", "title": "Test"}]
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(c))
    (tmp_path / "certs").mkdir()
    for name in ("caltopo.pem", "caltopo.key", "tak-ca.pem"):
        (tmp_path / "certs" / name).write_text("made up for this test")
    cfg = load_config(tmp_path / "config.yaml")
    assert cfg["maps"][0]["id"] == "MAP0001"
