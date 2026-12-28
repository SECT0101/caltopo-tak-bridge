"""The thirty-third review: files being written while something else reads them. A second bridge on the same
settings, a power cut straight after a save, and Windows refusing to replace a file another program has open."""
import asyncio
import logging
import os
import shutil
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest
import yaml

from caltopo_tak_bridge.bridge import Bridge
from caltopo_tak_bridge.config import load_config
from caltopo_tak_bridge.secrets import SecretStore
from caltopo_tak_setup import certs
from caltopo_tak_setup import web as w

from tests.test_thirty_second_review import _client, _page, _pem_pair

ROOT = Path(__file__).resolve().parents[1]
DENIED = PermissionError(13, "Access is denied")


def _start(cfg):
    return subprocess.Popen([sys.executable, "-m", "caltopo_tak_bridge", "run", "-c", str(cfg)], cwd=ROOT,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def _stop(p):
    p.terminate()
    try:
        p.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        p.kill()
        p.communicate()


@pytest.mark.skipif(os.name == "nt", reason="uses SIGTERM to stop the first bridge")
def test_a_second_bridge_on_the_same_settings_stops(tmp_path):
    """Two bridges on one settings folder (the README's run command typed while the bridge already runs, on
    Windows or with docker compose exec) both sent every TAK drawing to CalTopo, so each was there twice."""
    cfg = tmp_path / "config.yaml"
    shutil.copy(ROOT / "config.example.yaml", cfg)        # no TAK Server yet: it waits for its settings
    first = _start(cfg)
    try:
        for _ in range(100):
            if (tmp_path / "status.json").exists():
                break
            time.sleep(0.1)
        assert first.poll() is None
        second = _start(cfg)
        try:
            _, err = second.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            _stop(second)
            pytest.fail("the second bridge kept running beside the first")
        assert second.returncode == 5 and "Another bridge is already running" in err, err
        assert first.poll() is None                       # the one already running carries on
    finally:
        _stop(first)
    third = _start(cfg)                                   # the first one's lock went with it
    try:
        time.sleep(3)
        assert third.poll() is None
    finally:
        _stop(third)


def test_a_save_is_on_the_disk_before_it_replaces_the_old_file(tmp_path, monkeypatch):
    """Windows (and XFS, Rocky Linux's usual file system) may put the new name on the disk before the new
    contents. A power cut a few seconds after a save could then leave the settings, the saved passwords, a
    certificate or the list of items made on CalTopo empty or full of zeros."""
    synced, replaced = set(), []
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(fd):
        synced.add(os.path.realpath(f"/proc/self/fd/{fd}"))
        return real_fsync(fd)

    def replace(src, dst):
        replaced.append((os.path.realpath(src), Path(dst).name))
        return real_replace(src, dst)
    if not Path("/proc/self/fd").is_dir():
        pytest.skip("needs /proc to see which file was synced")
    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", replace)
    page = _page(tmp_path)                                         # the page's own settings (password hash)
    page.write_local({"tak": {"host": "tak.example.org"}})         # settings saved on the page
    SecretStore(tmp_path).set({"CALTOPO_CREDENTIAL_SECRET": "x"})  # saved passwords
    pem, kp = _pem_pair()
    certs.save_client(pem, "", tmp_path / "certs", "caltopo-main", key_data=kp, filename="a.pem")
    certs.save_client(pem, "", tmp_path / "certs", "caltopo-main", key_data=kp, filename="a.pem")   # replaces
    from caltopo_tak_bridge import fromtak
    ft = fromtak.FromTak(load_config(tmp_path / "config.yaml", check=False), tmp_path)
    ft.items = {"M-1": {"MAP01": {"id": "F1", "cls": "Marker", "fp": "x"}}}
    ft._save()
    kept = {"setup-page.json", "config.local.yaml", "secrets.json", "caltopo-main.pem", "caltopo-main.key",
            "from-tak.json"} & {name for _, name in replaced}
    assert len(kept) == 6, replaced
    for src, name in replaced:
        if name in kept:
            assert src in synced, f"{name} replaced before it was on the disk"


def _windows(monkeypatch, fail_times=2, calls=("replace",)):
    """Windows, where another program has the file open for the first few tries."""
    from caltopo_tak_bridge import files
    monkeypatch.setattr(files, "sys", types.SimpleNamespace(platform="win32"))
    tries = {}

    def flaky(real):
        def f(src, dst, *a, **k):
            n = tries[str(dst)] = tries.get(str(dst), 0) + 1
            if n <= fail_times:
                raise DENIED
            return real(src, dst, *a, **k)
        return f
    for name in calls:
        monkeypatch.setattr(os, name, flaky(getattr(os, name)))
    return tries


def test_on_windows_a_save_waits_for_a_program_reading_the_file(tmp_path, monkeypatch):
    """Windows can't replace a file while another program has it open, even for an instant: the bridge reading
    its settings, the setup page reading the status, a virus scanner. The save failed then, and the page said
    the disk was full."""
    page = _page(tmp_path)
    _windows(monkeypatch)
    page.write_local({"tak": {"host": "tak.example.org"}})
    SecretStore(tmp_path).set({"CALTOPO_CREDENTIAL_SECRET": "x"})
    assert page.local()["tak"]["host"] == "tak.example.org"
    assert SecretStore(tmp_path).get("CALTOPO_CREDENTIAL_SECRET") == "x"
    assert not list(tmp_path.glob("*.tmp"))


def test_on_windows_the_log_turns_over_while_the_log_screen_reads_it(tmp_path, monkeypatch, capsys):
    """Starting a new log file renames the old one, which Windows refuses while the setup page's Log screen
    has it open."""
    from caltopo_tak_bridge import LogFile
    h = LogFile(tmp_path / "bridge.log", maxBytes=300, backupCount=2, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(message)s"))
    _windows(monkeypatch, fail_times=1, calls=("replace", "rename"))
    for i in range(12):
        h.emit(logging.LogRecord("bridge", logging.INFO, __file__, 1, f"line {i} " + "x" * 40, None, None))
    h.close()
    assert (tmp_path / "bridge.log.1").exists()
    assert "Can't write the log file" not in capsys.readouterr().err


def test_a_save_that_fails_for_another_reason_doesnt_say_the_disk_is_full(tmp_path, monkeypatch, caplog):
    page = _page(tmp_path)

    def denied(*a, **k):
        raise DENIED
    monkeypatch.setattr(w.Page, "write_local", denied)

    async def go():
        c, token = await _client(page)
        try:
            r = await c.post("/tak", data={"csrf": token, "host": "tak.example.org", "port": "8089"})
            return r.status, await r.text()
        finally:
            await c.close()
    status, text = asyncio.run(go())
    assert status == 500 and "That couldn't be saved" in text and "Access is denied" in text
    assert "disk is full" not in text and "try again" in text

    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {"host": "x", "channels": {"main": {}}}}), encoding="utf-8")
    b = Bridge(load_config(tmp_path / "config.yaml", check=False))
    monkeypatch.setattr(os, "replace", denied)
    with caplog.at_level(logging.WARNING, logger="bridge"):
        b._status_once(str(tmp_path / "status.json"))
    said = " ".join(r.getMessage() for r in caplog.records)
    assert "can't write" in said and "Access is denied" in said and "disk is full" not in said


def test_removing_a_connection_that_cant_be_saved_keeps_its_certificate(tmp_path, monkeypatch):
    """Its certificate and key were deleted first and the settings saved after. When the save failed, the
    settings still named the connection, and its files were gone."""
    pem, kp = _pem_pair()
    cert, key, _ = certs.save_client(pem, "", tmp_path / "certs", "caltopo-spare", key_data=kp, filename="a.pem")
    page = _page(tmp_path)
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {"host": "x", "channels": {
        "main": {}, "spare": {"cert_file": "certs/caltopo-spare.pem", "key_file": "certs/caltopo-spare.key"}}}}),
        encoding="utf-8")

    def denied(*a, **k):
        raise DENIED
    monkeypatch.setattr(w.Page, "write_local", denied)

    async def go():
        c, token = await _client(page)
        try:
            r = await c.post("/tak/channel/remove", data={"csrf": token, "name": "spare"})
            return r.status
        finally:
            await c.close()
    assert asyncio.run(go()) == 500
    assert cert.exists() and key.exists()
