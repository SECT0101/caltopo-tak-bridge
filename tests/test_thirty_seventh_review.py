"""The thirty-seventh review: Python run as Administrator taking a module from the current folder, folder locks
going through links, the settings folder opened to Local Service during an upgrade, a certificate restore that
could fail unseen, saved passwords and the page password lost when their files couldn't be read, and smaller
fixes found on the way."""
import asyncio
import errno
import json
import logging
import os
import sys
import time
from pathlib import Path

import pytest
import yaml
from aiohttp.test_utils import TestClient, TestServer

from caltopo_tak_bridge import cot, icons
from caltopo_tak_bridge.caltopo import MapCache
from caltopo_tak_bridge.config import DEFAULTS, map_settings, merge
from caltopo_tak_setup.web import Page, make_app

ROOT = Path(__file__).resolve().parents[1]
PS1 = ROOT / "deploy" / "windows" / "CaltopoBridge.ps1"


def _ps_text():
    return PS1.read_text(encoding="utf-8")


def _ps_code():
    return [ln for ln in _ps_text().splitlines() if not ln.lstrip().startswith("#")]


def _between(text, start, end):
    return text[text.index(start):text.index(end, text.index(start))]


# --- the Windows script ---------------------------------------------------------------------------------

def test_python_run_as_administrator_takes_no_module_from_the_current_folder():
    """python -m pip (and -m venv) looked first in the folder the Administrator window was in, and any user can
    make C:\\pip\\. Python's own tools now run isolated (-I); the bridge and its page ignore PYTHON* settings (-E)
    and take modules only from the bridge's folder, which they run in."""
    code = _ps_code()
    tools = [ln for ln in code if "-m pip" in ln or "-m venv" in ln or "sys.version_info" in ln]
    assert len(tools) == 3 and all(" -I " in ln for ln in tools), tools
    assert all("--no-cache-dir" in ln for ln in code if "-m pip" in ln)
    ours = [ln for ln in code if ("-m caltopo_tak_" in ln or "'caltopo_tak_" in ln)]
    assert len(ours) >= 6 and all("-E" in ln for ln in ours), ours
    # The script's own modules: only from Windows' own folder and Program Files, set before anything else runs.
    text = _ps_text()
    assert text.index("$env:PSModulePath = ") < text.index("$ErrorActionPreference")


def test_locking_a_folder_never_goes_through_a_link():
    """icacls /T went through a junction in the settings folder and reset the owner and rights of the folder it
    pointed to. Links are looked for first now, without following any, and the lock stops if there is one."""
    text = _ps_text()
    acl = _between(text, "function Set-ExactAcl", "function Lock-BridgeDir")
    assert acl.index("Find-Links $Path") < acl.index("icacls.exe")
    assert "ReparsePoint" in _between(text, "function Find-Links", "function Set-ExactAcl")
    # The bridge and its page are stopped while -Setup locks their folders, and started again after.
    setup = _between(text, "function Invoke-Setup", "function Set-Up")
    assert setup.index("Stop-ScheduledTask") < setup.index("Set-Up") < setup.index("Start-ScheduledTask")
    assert "finally" in setup


def test_the_settings_folder_is_locked_once_and_not_opened_for_a_system_task():
    """-Setup locked the settings folder twice (the warning showed twice), and for tasks from an older install
    that ran as SYSTEM it opened the folder, saved passwords included, to every Local Service program."""
    text = _ps_text()
    assert "Set-Rights" not in text
    assert _between(text, "function Set-Up", "function Ask-Firewall").count("Lock-DataDir") == 1
    sids = _between(text, "function Get-ServiceSids", "function Find-Links")
    assert sids.index("LOCAL ?SERVICE") < sids.index("'S-1-5-19'")


def test_the_page_starts_the_bridge_by_its_own_id_and_uninstall_takes_the_firewall_rule():
    """The page's Start button was given to every Local Service program. It is given to the page's own task ID
    now. (Tested on Windows 11: Windows itself also lets any Local Service program start a task that runs as
    Local Service, and puts that back if it is taken off, so that can't be narrowed further.)"""
    text = _ps_text()
    assert "'(A;;GRGX;;;LS)'" not in text and "NT TASK\\$PageTask" in text
    assert "Remove-NetFirewallRule" in _between(text, "function Invoke-Uninstall", "function Invoke-Restart")
    assert "Set-NetFirewallRule -LocalPort $PagePort" in text


def test_someone_else_gets_a_clear_message_not_access_denied():
    text = _ps_text()
    assert "Test-Setting $Config" in text and "Test-Setting $statusFile" in text and "Test-Setting $log" in text


def test_the_page_starts_the_bridge_with_windows_own_schtasks():
    from caltopo_tak_setup import web as w
    src = (ROOT / "caltopo_tak_setup" / "web.py").read_text(encoding="utf-8")
    assert "create_subprocess_exec(_schtasks()," in src and 'create_subprocess_exec("schtasks"' not in src
    if sys.platform == "win32":
        assert os.path.isabs(w._schtasks()) and os.path.exists(w._schtasks())


# --- certificates -------------------------------------------------------------------------------------------

def _pem_pair(cn):
    import datetime as dt

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now).not_valid_after(now + dt.timedelta(days=30)).sign(key, hashes.SHA256()))
    return (cert.public_bytes(serialization.Encoding.PEM),
            key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))


def test_a_restore_that_fails_says_the_pair_may_not_match(tmp_path, monkeypatch):
    """The certificate already swapped was put back by writing a new copy, and a failure there was swallowed:
    the page said "unchanged" while a new certificate sat beside the old key. It is put back by renaming its
    copy now (no new space needed), and the page says so plainly when even that fails."""
    from caltopo_tak_setup import certs
    pem, kp = _pem_pair("first")
    certs.save_client(pem, "", tmp_path, "caltopo-main", key_data=kp, filename="a.pem")
    real = certs.replace
    pem2, kp2 = _pem_pair("second")

    def stuck(src, dst):
        if str(dst).endswith(".key") or str(src).endswith(".old"):
            raise PermissionError(13, "in use")
        real(src, dst)
    monkeypatch.setattr(certs, "replace", stuck)
    with pytest.raises(certs.CertError, match="may not belong together"):
        certs.save_client(pem2, "", tmp_path, "caltopo-main", key_data=kp2, filename="b.pem")

    # Usually it works, by renaming the copy: the old pair is back as it was.
    monkeypatch.setattr(certs, "replace", real)
    certs.save_client(pem, "", tmp_path, "caltopo-main", key_data=kp, filename="a.pem")
    before = {n: (tmp_path / n).read_bytes() for n in ("caltopo-main.pem", "caltopo-main.key")}

    def refuse_key(src, dst):
        if str(dst).endswith(".key") and str(src).endswith(".new"):
            raise PermissionError(13, "in use")
        real(src, dst)
    monkeypatch.setattr(certs, "replace", refuse_key)
    with pytest.raises(certs.CertError, match="unchanged"):
        certs.save_client(pem2, "", tmp_path, "caltopo-main", key_data=kp2, filename="b.pem")
    assert {n: (tmp_path / n).read_bytes() for n in before} == before


def test_a_backup_that_cant_be_written_leaves_no_half_copy(tmp_path, monkeypatch):
    """A backup cut short by a full disk was kept, counted towards the three kept, and could push out a good
    one; and the page blamed another program having the file open."""
    from caltopo_tak_setup import certs
    pem, kp = _pem_pair("first")
    certs.save_client(pem, "", tmp_path, "caltopo-main", key_data=kp, filename="a.pem")
    real = certs.write_new

    def full(path, data, private=False, sync=True):
        if str(path).endswith(".old"):
            Path(path).write_bytes(b"half")
            raise OSError(errno.ENOSPC, "No space left on device")
        real(path, data, private, sync)
    monkeypatch.setattr(certs, "write_new", full)
    pem2, kp2 = _pem_pair("second")
    with pytest.raises(certs.CertError, match="disk is full"):
        certs.save_client(pem2, "", tmp_path, "caltopo-main", key_data=kp2, filename="b.pem")
    assert not list(tmp_path.glob("*.old"))


# --- the bridge -------------------------------------------------------------------------------------------

def test_a_long_track_is_merged_without_reading_all_of_it():
    """Every change read the whole track to find points already held: about 22 ms per change at 100,000
    points. Only its end is read now."""
    now = int(time.time() * 1000)
    pts = [[-86.0, 36.0, 0, now - 200_000 + i] for i in range(100_000)]
    cache = MapCache("MAP01")
    geom = {"type": "LineString", "incremental": True, "coordinates": pts}
    cache.apply({"state": {"features": [{"id": "T1", "type": "Feature", "geometry": geom,
                                         "properties": {"class": "LiveTrack", "title": "T"}}]}}, full=True)
    started = time.perf_counter()
    for i in range(20):
        new = {"type": "LineString", "incremental": True,
               "coordinates": [[-86.0, 36.0, 0, now - 100_001 + i], [-86.0, 36.0, 0, now - 100_000 + i]]}
        cache.apply({"state": {"features": [{"id": "T1", "type": "Feature", "geometry": new,
                                             "properties": {"class": "LiveTrack"}}]}})
    assert (time.perf_counter() - started) / 20 < 0.005
    # Each new point once; the repeated last point not at all.
    assert len(cache.features["LiveTrack/T1"]["geometry"]["coordinates"]) == 100_020


def test_markers_are_worked_out_once_and_a_bidi_mark_is_dropped():
    """The keyword check still took up to 7 ms for a hostile marker, on every map read. Each marker is worked
    out once now."""
    icons._resolve.cache_clear()
    text = "x " + "clos" * 150
    icons.resolve("point", text)
    started = time.perf_counter()
    for _ in range(1000):
        icons.resolve("point", text)
    assert time.perf_counter() - started < 0.1
    assert cot.NAME_CONTROL.sub("", "A\u061cB") == "AB"            # Arabic letter mark, a text-direction mark


def test_the_from_tak_folder_is_looked_for_again(tmp_path, monkeypatch):
    """Its ID was kept until the program restarted: a folder deleted in CalTopo was used anyway, and an answer
    with no ID was kept as "no folder" for good."""
    from caltopo_tak_bridge import fromtak
    cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}}})
    ft = fromtak.FromTak(cfg, tmp_path)
    reads = []
    answers = [{}, {"id": "F-1"}]

    class Client:
        async def since(self, mid, ts):
            reads.append(mid)
            return {"state": {"features": []}}

        async def request(self, method, path, body=None):
            return answers.pop(0)
    ms = map_settings(cfg, {"id": "MAP01", "tak_items_folder": "From TAK"})

    async def three():
        return [await ft._folder(ms, Client()) for _ in range(3)]
    assert asyncio.run(three()) == ["", "F-1", "F-1"] and len(reads) == 2
    monkeypatch.setattr(fromtak, "FOLDER_RECHECK_SECONDS", -1)
    answers.append({"id": "F-2"})
    assert asyncio.run(ft._folder(ms, Client())) == "F-2"


# --- saved passwords and the page's own settings ------------------------------------------------------------

def _locked(monkeypatch, name):
    """As if a virus scanner held the file open: it is there, but reading it fails."""
    real = Path.read_text

    def read_text(self, *a, **k):
        if self.name == name:
            raise PermissionError(13, "The process cannot access the file because it is being used by another process")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "read_text", read_text)


def test_a_secrets_file_that_cant_be_read_isnt_written_over(tmp_path, monkeypatch):
    """A secrets.json that couldn't be read for a moment counted as empty, and the next save wrote it back
    holding only the new value: every other saved password was gone. A damaged one is kept aside now, too."""
    from caltopo_tak_bridge.secrets import SecretStore, SecretsUnreadable
    st = SecretStore(tmp_path)
    st.set({"A": "one", "B": "two"})
    good = (tmp_path / "secrets.json").read_bytes()
    with monkeypatch.context() as m:
        _locked(m, "secrets.json")
        with pytest.raises(SecretsUnreadable, match="just now"):
            st.set({"C": "three"})
        with pytest.raises(SecretsUnreadable):
            st.forget(["A"])
    assert (tmp_path / "secrets.json").read_bytes() == good
    assert st.get("A", environ={}) == "one" and st.get("B", environ={}) == "two"
    # Damaged contents: made afresh, as before, but the damaged file is kept.
    (tmp_path / "secrets.json").write_text("{not json")
    st.set({"C": "three"})
    assert st.get("C", environ={}) == "three"
    assert (tmp_path / "secrets.json.damaged").read_text() == "{not json"


def _page(tmp_path):
    from caltopo_tak_setup import auth
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {"host": "x", "channels": {"main": {}}}}), encoding="utf-8")
    (tmp_path / "setup-page.json").write_text(json.dumps({"password_hash": auth.hash_password("correct horse 1")}))
    return Page(tmp_path / "config.yaml")


def test_a_page_settings_file_that_cant_be_read_doesnt_open_choose_a_password(tmp_path, monkeypatch):
    """It counted as "no password yet" while it couldn't be opened: anyone at the bridge's computer could choose
    a new one, and a save wrote the file back without the settings it held."""
    from caltopo_tak_setup.web import SettingsUnreadable
    page = _page(tmp_path)
    before = (tmp_path / "setup-page.json").read_text()
    _locked(monkeypatch, "setup-page.json")

    async def go():
        async with TestClient(TestServer(make_app(page))) as c:
            for path in ("/first", "/login", "/status"):
                r = await c.get(path, allow_redirects=False)
                assert r.status == 503, path
            host = f"{c.server.host}:{c.server.port}"
            r = await c.post("/first", data={"pw": "new password 12", "again": "new password 12"},
                             headers={"Origin": f"http://{host}"}, allow_redirects=False)
            assert r.status == 503
    asyncio.run(go())
    with pytest.raises(SettingsUnreadable):
        page.save_settings(port=9000)
    monkeypatch.undo()
    assert (tmp_path / "setup-page.json").read_text() == before


def test_only_the_running_bridge_writes_its_log_file(tmp_path):
    """check-config, set-secret and the rest wrote the log file too, often from an Administrator window: a log
    file set to somewhere else in the settings was made or renamed with those rights."""
    from caltopo_tak_bridge import __main__ as m
    log_file = tmp_path / "elsewhere" / "x.log"
    cfg = merge(DEFAULTS, {"logging": {"file": str(log_file)}})
    root = logging.getLogger()
    saved = root.handlers[:]
    try:
        root.handlers = []
        m._logging(cfg, to_file=False)
        assert not log_file.parent.exists()
    finally:
        for hd in root.handlers:
            if hd not in saved:
                hd.close()
        root.handlers = saved
    # Map titles and errors from CalTopo are printed without control characters (terminal escape sequences).
    assert m._plain("Map\x1b]0;owned\x07 title") == "Map]0;owned title"


def test_the_map_form_escapes_a_hand_typed_map_id_and_allows_an_hour_between_checks():
    from caltopo_tak_setup import web as w
    cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}}})
    mid = 'x"><form action=//evil>'
    assert "<form action=//evil>" not in w._map_form(cfg, mid, "T", {"id": mid, "title": "T"})
    src = (ROOT / "caltopo_tak_setup" / "web.py").read_text(encoding="utf-8")
    assert 'max="3600" value="{h(cc[\'update_seconds\'])}"' in src
    assert 'min(3600, int(_field(f, "update_seconds")' in src
