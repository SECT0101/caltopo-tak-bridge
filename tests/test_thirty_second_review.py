"""The thirty-second review: the real Docker containers for a long run, the log turning over, and a full disk."""
import asyncio
import datetime as dt
import errno
import json
import logging
import os
import time

import pytest
import yaml
from aiohttp.test_utils import TestClient, TestServer
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from caltopo_tak_bridge.bridge import Bridge
from caltopo_tak_bridge.config import load_config
from caltopo_tak_setup import auth, certs
from caltopo_tak_setup import web as w

FULL = OSError(errno.ENOSPC, "No space left on device")


def _pem_pair(cn="bridge"):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now).not_valid_after(now + dt.timedelta(days=30)).sign(key, hashes.SHA256()))
    return (cert.public_bytes(serialization.Encoding.PEM),
            key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))


def test_a_certificate_load_on_a_full_disk_leaves_the_one_in_use(tmp_path, monkeypatch):
    """The old certificate was moved aside first and the new one written after. On a full disk that left an
    empty certificate (or a certificate with no key) in place, which the bridge then loaded, and a bare
    "500 Internal Server Error" on the page."""
    pem, kp = _pem_pair("first")
    certs.save_client(pem, "", tmp_path, "caltopo-main", key_data=kp, filename="a.pem")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    real_fdopen = os.fdopen

    class Full:
        def __init__(self, fd, mode):
            self.fh = real_fdopen(fd, mode)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.fh.close()

        def write(self, data):
            raise FULL
    monkeypatch.setattr(os, "fdopen", Full)
    pem2, kp2 = _pem_pair("second")
    with pytest.raises(certs.CertError, match="couldn't be saved .No space left on device., so the one in use is unchanged"):
        certs.save_client(pem2, "", tmp_path, "caltopo-main", key_data=kp2, filename="b.pem")
    with pytest.raises(certs.CertError, match="couldn't be saved"):
        certs.save_ca(pem2, "", "ca.pem", tmp_path / "tak-ca.pem")
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before      # nothing moved, nothing left behind


def test_the_key_is_private_from_the_first_byte(tmp_path):
    pem, kp = _pem_pair()
    _, key_path, _ = certs.save_client(pem, "", tmp_path, "caltopo-main", key_data=kp, filename="a.pem")
    if os.name != "nt":
        assert key_path.stat().st_mode & 0o777 == 0o600


def _page(tmp_path):
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {"host": "x", "channels": {"main": {}}}}), encoding="utf-8")
    page = w.Page(tmp_path / "config.yaml")
    page.save_settings(password_hash=auth.hash_password("correct horse 1"))
    return page


async def _client(page):
    c = TestClient(TestServer(w.make_app(page)))
    await c.start_server()
    s, tag = c.server.app[w.SESSIONS], auth.password_tag(page.settings()["password_hash"])
    tok = s.start("t", tag)
    c.session.cookie_jar.update_cookies({w.COOKIE: tok})
    return c, s.get(tok, tag)["csrf"]


def test_a_save_on_a_full_disk_says_so_in_words(tmp_path, monkeypatch):
    page = _page(tmp_path)

    def full(*a, **k):
        raise FULL
    monkeypatch.setattr(w.Page, "write_local", full)

    async def go():
        c, token = await _client(page)
        try:
            r = await c.post("/tak", data={"csrf": token, "host": "tak.example.org", "port": "8089"})
            return r.status, await r.text(), r.headers.get("Content-Security-Policy", "")
        finally:
            await c.close()
    status, text, csp = asyncio.run(go())
    assert status == 500 and "That couldn't be saved" in text and "No space left on device" in text
    assert "disk is full" in text and "default-src 'none'" in csp


def test_status_says_the_disk_is_full_rather_than_the_bridge_isnt_running(tmp_path, monkeypatch):
    page = _page(tmp_path)
    (tmp_path / "status.json").write_text(json.dumps({"time": time.time() - 120, "tak": {}, "maps": []}), encoding="utf-8")

    async def go():
        c, _ = await _client(page)
        try:
            return await (await c.get("/status")).text()
        finally:
            await c.close()
    assert "isn't running" in asyncio.run(go())
    import shutil
    monkeypatch.setattr(shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(100, 100, 0))
    text = asyncio.run(go())
    assert "The disk is full" in text and "isn't running" not in text


def test_a_log_file_that_cant_be_written_is_said_once_not_every_line(tmp_path, capsys):
    """Each log line printed a Python error of twenty lines or so to the console (Docker's log), so the
    real messages were lost in them."""
    from caltopo_tak_bridge import LogFile
    h = LogFile(tmp_path / "bridge.log", maxBytes=1024 * 1024, backupCount=2, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(message)s"))
    rec = logging.LogRecord("bridge", logging.INFO, __file__, 1, "a line", None, None)
    h.emit(rec)
    real = h.stream

    class Full:
        def write(self, text):
            raise FULL

        def flush(self):
            pass

        def tell(self):
            return 0

        def seek(self, *a):
            return 0
    h.stream = Full()
    for _ in range(5):
        h.emit(rec)
    err = capsys.readouterr().err
    assert err.count("Can't write the log file") == 1 and "No space left on device" in err and "Traceback" not in err
    h.stream = real
    h.emit(rec)
    assert "can be written again" in capsys.readouterr().err
    h.close()
    assert (tmp_path / "bridge.log").read_text(encoding="utf-8").count("a line") == 2


def test_the_bridge_says_once_that_it_cant_write_its_status(tmp_path, caplog):
    """It only said so at debug level, which nobody sees, while the setup page and Docker's health check
    took the bridge for stopped."""
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {"host": "x", "channels": {"main": {}}}}), encoding="utf-8")
    b = Bridge(load_config(tmp_path / "config.yaml", check=False))
    gone = tmp_path / "no-such-folder" / "status.json"
    with caplog.at_level(logging.INFO, logger="bridge"):
        for _ in range(3):
            b._status_once(str(gone))
        assert sum("can't write" in r.getMessage() for r in caplog.records) == 1
        b._status_once(str(tmp_path / "status.json"))
        assert any("can be written again" in r.getMessage() for r in caplog.records)


def test_the_list_of_items_from_tak_is_saved_once_the_disk_has_room(tmp_path, caplog):
    """While the disk was full the bridge logged an error every two seconds, and once there was room again the
    list stayed unsaved until the next TAK drawing changed, so a restart could forget what it had made."""
    from caltopo_tak_bridge import fromtak
    from caltopo_tak_bridge.config import DEFAULTS, merge
    ft = fromtak.FromTak(merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}}}), tmp_path)
    ft.path = tmp_path / "not-yet" / "from-tak.json"
    ft.items = {"M-1": {"MAP01": {"id": "F1", "cls": "Marker", "fp": "x"}}}

    async def go():
        with caplog.at_level(logging.INFO, logger="from-tak"):
            for _ in range(3):
                ft._save()
            (tmp_path / "not-yet").mkdir()
            task = asyncio.create_task(ft.run())
            await asyncio.sleep(2.5)
            task.cancel()
    asyncio.run(go())
    assert sum("could not save" in r.getMessage() for r in caplog.records) == 1
    assert json.loads(ft.path.read_text(encoding="utf-8")) == ft.items
    assert any("saved" in r.getMessage() and "again" in r.getMessage() for r in caplog.records)
