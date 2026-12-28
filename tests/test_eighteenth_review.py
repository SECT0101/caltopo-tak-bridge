"""The eighteenth review (a deep dive): the TAK Test button trusting a certificate TAK Server turns away,
a key with a password stopping the bridge to ask on the console, plain words for TAK connection errors,
certificate files people actually have, a renamed "From TAK" folder, and stopping Docker quickly."""
import asyncio
import datetime as dt
import json
import signal
import socket
import ssl
import subprocess
import sys

import pytest
import yaml
from aiohttp.test_utils import TestClient, TestServer
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID

from caltopo_tak_bridge import tak as takmod
from caltopo_tak_bridge.caltopo import CalTopoClient, CalTopoRefused
from caltopo_tak_bridge.config import DEFAULTS, map_settings, merge
from caltopo_tak_bridge.fromtak import FromTak
from caltopo_tak_setup import auth, certs as certmod
from caltopo_tak_setup.web import Page, make_app

from .test_outages import ROOT, _server_ctx, needs_openssl


@pytest.fixture()
def certs(tmp_path):
    out = tmp_path / "certs"
    subprocess.run(["bash", str(ROOT / "tools" / "make_test_certs.sh"), str(out)], check=True, capture_output=True)
    return out


def _self_signed(cn: str, key=None):
    key = key or ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
            .not_valid_after(now + dt.timedelta(days=30)).sign(key, None if isinstance(key, ed25519.Ed25519PrivateKey)
                                                               else hashes.SHA256()))
    return key, cert


def _tak(certs, port, cert="caltopo"):
    return ({"host": "localhost", "port": port, "ca_file": str(certs / "tak-ca.pem")},
            {"cert_file": str(certs / f"{cert}.pem"), "key_file": str(certs / f"{cert}.key")})


@needs_openssl
@pytest.mark.parametrize("version", [ssl.TLSVersion.TLSv1_2, ssl.TLSVersion.TLSv1_3])
def test_the_tak_test_says_when_tak_server_turns_the_certificate_away(certs, version):
    """Before: with TLS 1.3 the sign-in looks finished before TAK Server checks the bridge's certificate, so
    the TAK screen's Test button (and check-tak) said "connected" for a certificate TAK Server turned away."""
    key, cert = _self_signed("someone else's certificate")
    (certs / "outsider.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (certs / "outsider.key").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                           serialization.NoEncryption()))

    async def go():
        ctx = _server_ctx(certs)
        ctx.maximum_version = version

        async def handle(reader, writer):
            try:
                await reader.read(100)
            except (OSError, ssl.SSLError):
                pass
            writer.close()
        server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=ctx)
        port = server.sockets[0].getsockname()[1]
        try:
            good = await takmod.probe(*_tak(certs, port))
            bad = await takmod.probe(*_tak(certs, port, "outsider"))
        finally:
            server.close()
        return good, bad
    good, bad = asyncio.run(go())
    assert good == ""
    assert "turned the bridge away" in bad and "certificate" in bad


def test_a_key_with_a_password_never_stops_to_ask_on_the_console(tmp_path):
    """Before: a key with a password, and none saved for it, made OpenSSL ask for one on the console, and the
    bridge (or check-tak run in a window) sat there waiting. Now it fails at once and says what to check."""
    key, cert = _self_signed("bridge")
    (tmp_path / "c.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (tmp_path / "c.key").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                       serialization.BestAvailableEncryption(b"secret pw")))
    code = (f"import sys; sys.path.insert(0, {str(ROOT)!r})\n"
            "from caltopo_tak_bridge.tak import make_ssl_context, describe_error\n"
            f"t = {{'ca_file': '', 'host': 'x'}}; ch = {{'cert_file': {str(tmp_path / 'c.pem')!r}, "
            f"'key_file': {str(tmp_path / 'c.key')!r}}}\n"
            "try:\n    make_ssl_context(t, ch, None)\nexcept Exception as e:\n    print(type(e).__name__, describe_error(e))\n")
    # A terminal of its own (a new session, as when run in a window) is where OpenSSL would have asked.
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30,
                       stdin=subprocess.DEVNULL, start_new_session=True)
    assert r.stdout.startswith("SSLError") and "password" in r.stdout, r.stdout + r.stderr
    assert "pass phrase" not in r.stdout + r.stderr


def test_tak_connection_errors_come_with_what_to_do():
    e = takmod.explain
    assert "strict_x509: false" in e(ssl.SSLCertVerificationError(
        "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: CA cert does not include key usage extension"))
    assert "doesn't name the address" in e(ssl.SSLCertVerificationError(
        "certificate verify failed: IP address mismatch, certificate is not valid for '10.0.0.5'."))
    assert "truststore" in e(ssl.SSLCertVerificationError(
        "certificate verify failed: self-signed certificate in certificate chain"))
    assert "8089" in e(ssl.SSLError("[SSL: WRONG_VERSION_NUMBER] wrong version number"))
    assert "Nothing answered" in e(ConnectionRefusedError(111, "Connect call failed"))
    assert "can't be found" in e(socket.gaierror(-2, "Name or service not known"))
    assert "password" in e(ssl.SSLError("[SSL] PEM lib (_ssl.c:4192)"))
    assert "turned the bridge away" in e(ssl.SSLError("[SSL: SSLV3_ALERT_BAD_CERTIFICATE] sslv3 alert bad certificate"))
    assert "turned the bridge away" in e(ConnectionResetError(), quick=True)
    assert e(ConnectionResetError()) == ""                # a reset long after connecting says nothing about certificates
    assert takmod.describe_error(ConnectionResetError(), quick=True).startswith("ConnectionResetError. TAK Server")


def test_the_status_screen_says_why_a_tak_connection_is_down(tmp_path):
    """Before: the Status screen only said "not connected"; why was in the log alone."""
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {"host": "x", "channels": {"main": {}}}}), encoding="utf-8")
    (tmp_path / "setup-page.json").write_text(json.dumps({"password_hash": auth.hash_password("correct horse 1")}))
    import time
    (tmp_path / "status.json").write_text(json.dumps({
        "time": time.time(), "started": time.time(), "caltopo": {"url": "https://caltopo.com", "signed": False},
        "tak": {"main": {"connected": False, "sent": 0, "received": 0, "types": {},
                         "error": "ConnectionResetError. " + takmod.TURNED_DOWN}},
        "maps": []}))
    page = Page(tmp_path / "config.yaml")

    async def go():
        async with TestClient(TestServer(make_app(page))) as c:
            from caltopo_tak_setup import web as w
            s = c.server.app[w.SESSIONS]
            tag = auth.password_tag(page.settings()["password_hash"])
            c.session.cookie_jar.update_cookies({w.COOKIE: s.start("t", tag)})
            return await (await c.get("/status")).text()
    assert "turned the bridge away" in asyncio.run(go())


def test_certificate_files_people_actually_have(tmp_path):
    """Before: a user's own .p12 loaded as the certificate authority was taken as it was (and TAK then failed with no hint),
    even with a certificate authority inside it; a key of a kind TAK Server doesn't make was a server error; a folder given as a certificate file was a server error on the Status screen."""
    ca_key, ca = _self_signed("TAK CA")

    user_key, user = _self_signed("bridge")
    alone = pkcs12.serialize_key_and_certificates(b"bridge", user_key, user, None,
                                                  serialization.BestAvailableEncryption(b"test-only"))
    with pytest.raises(certmod.CertError, match="Load it under Connections"):
        certmod.save_ca(alone, "test-only", "bridge.p12", tmp_path / "ca2.pem")
    with_ca = pkcs12.serialize_key_and_certificates(b"bridge", user_key, user, [ca],
                                                    serialization.BestAvailableEncryption(b"test-only"))
    with pytest.raises(certmod.CertError, match="Load it under Connections"):
        certmod.save_ca(with_ca, "test-only", "bridge.p12", tmp_path / "ca3.pem")
    assert not (tmp_path / "ca3.pem").exists()

    ek, ec_cert = _self_signed("ed", ed25519.Ed25519PrivateKey.generate())
    with pytest.raises(certmod.CertError, match="isn't a TAK certificate"):
        certmod.save_client(ec_cert.public_bytes(serialization.Encoding.PEM), "", tmp_path / "c", "caltopo-ed",
                            key_data=ek.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                      serialization.NoEncryption()), filename="ed.pem")
    assert not (tmp_path / "c" / "caltopo-ed.key").exists()
    assert "can't be read" in certmod.describe_file(str(tmp_path))["problem"]


def test_a_new_from_tak_folder_name_takes_effect(tmp_path):
    """Before: the folder was remembered by map alone, so a new name typed on the Maps screen was ignored until
    the program itself restarted, and items kept going into the old folder."""
    cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}}})
    ft = FromTak(cfg, tmp_path)
    made = []

    class Client:
        async def since(self, mid, ts):
            return {"state": {"features": [{"id": "F-OLD", "properties": {"class": "Folder", "title": "From TAK"}}]}}

        async def request(self, method, path, body=None):
            made.append(body["properties"]["title"])
            return {"id": "F-NEW"}

    async def go():
        ms = map_settings(cfg, {"id": "MAP01", "tak_items_folder": "From TAK"})
        first = await ft._folder(ms, Client())
        ms = map_settings(cfg, {"id": "MAP01", "tak_items_folder": "Team B"})
        return first, await ft._folder(ms, Client())
    assert asyncio.run(go()) == ("F-OLD", "F-NEW") and made == ["Team B"]
    assert {"F-OLD", "F-NEW"} <= ft.made_here("MAP01")


def test_the_caltopo_screen_saves_with_any_account_id_connect_accepts(tmp_path):
    """Before: Connect accepted an account ID with a dash or underscore, then the CalTopo screen's Save refused
    the same ID ("letters and digits only"), so nothing else on that screen could be saved."""
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {"host": "x", "channels": {"main": {}}}}), encoding="utf-8")
    (tmp_path / "setup-page.json").write_text(json.dumps({"password_hash": auth.hash_password("correct horse 1")}))
    page = Page(tmp_path / "config.yaml")

    async def go():
        async with TestClient(TestServer(make_app(page))) as c:
            from caltopo_tak_setup import web as w
            s = c.server.app[w.SESSIONS]
            tag = auth.password_tag(page.settings()["password_hash"])
            tok = s.start("t", tag)
            c.session.cookie_jar.update_cookies({w.COOKIE: tok})
            r = await c.post("/caltopo", data={"csrf": s.get(tok, tag)["csrf"], "url": "https://caltopo.com",
                                              "team_id": "AB_12-cd", "update_seconds": "7"},
                             headers={"Origin": f"http://{c.server.host}:{c.server.port}"}, allow_redirects=False)
            return r.status
    assert asyncio.run(go()) == 302
    assert page.local()["caltopo"]["team_id"] == "AB_12-cd" and page.local()["caltopo"]["update_seconds"] == 7


def test_a_refused_signed_request_mentions_the_clock():
    """A computer clock a few minutes off makes CalTopo turn down every signed request, which looked exactly
    like a wrong credential."""
    async def go():
        from aiohttp import web

        async def no(request):
            return web.json_response({"status": "error", "message": "Invalid signature"}, status=401)
        app = web.Application()
        app.router.add_get("/api/v1/map/MAP01/since/0", no)
        async with TestServer(app) as srv:
            c = CalTopoClient(f"http://{srv.host}:{srv.port}", "ACCT", "CRED", "c2VjcmV0")
            try:
                await c.since("MAP01", 0)
            except CalTopoRefused as e:
                return str(e)
            finally:
                await c.close()
    assert "clock" in asyncio.run(go())


def test_docker_can_stop_the_bridge_while_it_waits_for_its_settings(tmp_path, monkeypatch):
    """Docker stops a container with SIGTERM, which the first process in a container ignores unless it handles
    it. A bridge still waiting for its settings took ten seconds to stop, then was killed."""
    from caltopo_tak_bridge import __main__ as m
    from caltopo_tak_bridge.config import ConfigError
    seen = {}

    def fake_wait(path):
        seen["handler"] = signal.getsignal(signal.SIGTERM)
        raise ConfigError("stop here")
    before = signal.getsignal(signal.SIGTERM)
    monkeypatch.setattr(m, "_wait_for_settings", fake_wait)
    try:
        assert m.main(["run", "-c", str(tmp_path / "config.yaml")]) == 2
    finally:
        signal.signal(signal.SIGTERM, before)
    assert seen["handler"] not in (signal.SIG_DFL, signal.SIG_IGN, None)
