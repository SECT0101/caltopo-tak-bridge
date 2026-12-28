"""The thirty-ninth review: the sign-in lock-out still dodged with many addresses (127.x.y.z on the computer
itself), the from-TAK limits got round by updating items already waiting, a certificate authority that
couldn't be left empty, nested JSON, map titles forging log lines, and the Windows
page listening on the network when other computers weren't allowed."""
import asyncio
import json
import re
import logging
import time
from pathlib import Path

import pytest
import yaml
from aiohttp import web as aioweb
from aiohttp.test_utils import TestClient, TestServer
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding

from caltopo_tak_bridge import fromtak
from caltopo_tak_bridge.caltopo import CalTopoClient, CalTopoError
from caltopo_tak_bridge.config import DEFAULTS, load_config, map_settings, merge, validate
from caltopo_tak_setup import auth, certs
from caltopo_tak_setup import web as w
from caltopo_tak_setup.web import Page, make_app

from .test_fromtak import marker
from .test_thirty_eighth_review import _drawing, _from_tak, _locked, _page, _parent, _signed_in

ROOT = Path(__file__).resolve().parents[1]
PS1 = ROOT / "deploy" / "windows" / "CaltopoBridge.ps1"


# --- signing in -------------------------------------------------------------------------------------------

def test_every_address_on_the_computer_itself_counts_as_one():
    """Any program on the computer can connect from any 127.x.y.z: each was a lock-out of its own."""
    assert auth.client_key("127.0.0.1") == auth.client_key("127.0.0.5") == auth.client_key("127.12.34.56") \
        == auth.client_key("::1") == auth.client_key("::ffff:127.0.0.9")
    assert auth.client_key("10.0.0.7") == "10.0.0.7"


def test_many_wrong_passwords_from_anywhere_slow_every_try_down():
    now = [0.0]
    s = auth.Sessions(clock=lambda: now[0])
    assert s.pause() == auth.WRONG_PASSWORD_PAUSE
    for i in range(auth.MANY_FAILS + 1):
        s.failed(f"10.0.{i // 250}.{i % 250}")
    assert s.pause() == auth.MANY_FAILS_PAUSE
    now[0] += auth.LOCK_SECONDS + 1
    assert s.pause() == auth.WRONG_PASSWORD_PAUSE


def test_a_flood_of_guesses_doesnt_keep_out_an_address_that_signed_in_before(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "WRONG_PASSWORD_PAUSE", 0.4)
    monkeypatch.setattr(auth, "MAX_WAITING_SIGN_INS", 2)
    page = _page(tmp_path, proxies="127.0.0.1/32,::1/128")

    async def go():
        async with TestClient(TestServer(make_app(page))) as c:
            origin = {"Origin": f"http://{c.server.host}:{c.server.port}"}

            def try_from(addr, pw):
                return c.post("/login", data={"pw": pw}, allow_redirects=False,
                              headers={**origin, "X-Forwarded-For": addr})
            r = await try_from("198.51.100.7", "correct horse 1")
            assert r.status == 302
            flood = [asyncio.ensure_future(try_from(f"203.0.113.{i}", "guess")) for i in range(6)]
            await asyncio.sleep(0.1)
            started = time.monotonic()
            r = await try_from("198.51.100.7", "correct horse 1")
            assert r.status == 302 and time.monotonic() - started < 0.4
            await asyncio.gather(*flood)
    asyncio.run(go())


# --- items drawn in TAK -------------------------------------------------------------------------------------

def test_an_update_to_a_waiting_item_counts_against_the_limits(tmp_path, monkeypatch):
    """Many small items, each sent again with thousands of points, got round the limit on points waiting."""
    monkeypatch.setattr(fromtak, "MAX_WAITING_POINTS", 30)
    monkeypatch.setattr(fromtak, "MAX_WAITING_POINTS_PER_SENDER", 30)
    ft = _from_tak(tmp_path)
    a = _parent("ALPHA-1", "ANDROID-1")
    for i in range(3):
        ft.on_cot("main", _drawing(f"D-{i}", 2, a))
    for i in range(3):
        ft.on_cot("main", _drawing(f"D-{i}", 20, a))
    assert sum(it.points for _, it in ft.pending.values()) <= 30
    ft.on_cot("main", _drawing("D-0", 5, a))                  # a smaller change is still taken
    assert ft.pending["D-0"][1].points == 5


def test_one_tak_user_cant_take_every_point(tmp_path, monkeypatch):
    monkeypatch.setattr(fromtak, "MAX_WAITING_POINTS", 100)
    monkeypatch.setattr(fromtak, "MAX_WAITING_POINTS_PER_SENDER", 25)
    ft = _from_tak(tmp_path)
    a = _parent("ALPHA-1", "ANDROID-1")
    for i in range(4):
        ft.on_cot("main", _drawing(f"A-{i}", 10, a))
    ft.on_cot("main", marker(uid="B-0", parent=_parent("BRAVO-1", "ANDROID-2")))
    assert sorted(ft.pending) == ["A-0", "A-1", "B-0"]


# --- CalTopo's answers ------------------------------------------------------------------------------------

def test_json_nested_too_deep_is_a_caltopo_error(monkeypatch):
    # How deep Python can read depends on the system (Python 3.14 on Linux reads this one), so the error it
    # gives past that is made here.
    from caltopo_tak_bridge import caltopo

    def too_deep(text, *a, **k):
        raise RecursionError("maximum recursion depth exceeded while decoding a JSON array")
    monkeypatch.setattr(caltopo.json, "loads", too_deep)

    async def deep(request):
        return aioweb.Response(text="[" * 100000 + "]" * 100000, content_type="application/json")

    async def go():
        app = aioweb.Application()
        app.router.add_get("/{tail:.*}", deep)
        async with TestServer(app) as srv:
            c = CalTopoClient(f"http://{srv.host}:{srv.port}", "TEAM1", "ID", "c2VjcmV0")
            try:
                with pytest.raises(CalTopoError, match="isn't JSON"):
                    await c.request("GET", "/api/v1/acct/TEAM1/since/0")
            finally:
                await c.close()
    asyncio.run(go())


def test_map_titles_cant_make_log_lines_of_their_own():
    cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}}})
    ms = map_settings(cfg, {"id": "MAP01", "title": "Search\n2026-12-19 ERROR bridge: made up\u2028line"})
    assert "\n" not in ms["title"] and "\u2028" not in ms["title"] and ms["title"].startswith("Search")
    assert map_settings(cfg, {"id": "MAP01", "title": "\n"})["title"] == "MAP01"


# --- certificates and settings ----------------------------------------------------------------------------

def _ca_der():
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Test CA")])
    import datetime as dt
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now).not_valid_after(now + dt.timedelta(days=30))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True).sign(key, hashes.SHA256()))
    return cert.public_bytes(Encoding.DER)


def test_a_certificate_authority_in_binary_form_is_refused(tmp_path):
    """Binary .cer and .der files were taken out on the user's choice (TAK Server gives out a truststore .p12
    or a .pem): they get a plain message and nothing is saved."""
    for name in ("ca.cer", "ca.der", "ca.crt"):
        out = tmp_path / f"{name}.pem"
        with pytest.raises(certs.CertError):
            certs.save_ca(_ca_der(), "", name, out)
        assert not out.exists()


def test_the_example_settings_need_no_certificate_authority(tmp_path):
    """Its example named certs/tak-ca.pem, so a TAK Server with a public certificate (Let's Encrypt), where the
    README says to leave it empty, never got past "doesn't exist yet"."""
    c = yaml.safe_load((ROOT / "config.example.yaml").read_text(encoding="utf-8"))
    c["tak"]["host"] = "tak.example.org"
    c["tak"]["channels"] = {"main": {}}
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(c), encoding="utf-8")
    assert not [p for p in validate(load_config(tmp_path / "config.yaml", check=False)) if "authority" in p]


def test_a_credential_isnt_kept_when_its_settings_cant_be_saved(tmp_path, monkeypatch):
    page = _page(tmp_path)
    page.store.set({"CALTOPO_CREDENTIAL_ID": "OLDID", "CALTOPO_CREDENTIAL_SECRET": "b2xk"})

    def full(section, values):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(page, "update_local", full)

    async def go():
        async with TestClient(TestServer(make_app(page))) as c:
            csrf, origin = _signed_in(c, page)
            r = await c.post("/caltopo", data={"csrf": csrf, "url": "https://caltopo.com", "team_id": "NEWTEAM",
                                               "cred_id": "NEWID", "cred_secret": "bmV3", "update_seconds": "30"},
                             headers=origin, allow_redirects=False)
            assert r.status == 302
    asyncio.run(go())
    assert page.store.get("CALTOPO_CREDENTIAL_ID", environ={}) == "OLDID"
    assert page.store.get("CALTOPO_CREDENTIAL_SECRET", environ={}) == "b2xk"


def test_a_new_credential_starts_a_bridge_that_stopped_over_the_old_one(tmp_path):
    from caltopo_tak_bridge.bridge import REFUSED_WHY
    page = _page(tmp_path)
    (tmp_path / "bridge.stopped").write_text(REFUSED_WHY + "\n", encoding="utf-8")

    async def go():
        async with TestClient(TestServer(make_app(page))) as c:
            csrf, origin = _signed_in(c, page)
            await c.post("/caltopo", data={"csrf": csrf, "url": "https://caltopo.com", "team_id": "TEAM1",
                                           "cred_id": "NEWID", "cred_secret": "bmV3", "update_seconds": "30"},
                         headers=origin, allow_redirects=False)
    asyncio.run(go())
    assert not (tmp_path / "bridge.stopped").exists()
    # Stopped from the page: left stopped.
    (tmp_path / "bridge.stopped").write_text("stopped from the setup page\n", encoding="utf-8")
    asyncio.run(go())
    assert (tmp_path / "bridge.stopped").exists()


def test_an_unreadable_page_settings_file_is_logged_once(tmp_path, monkeypatch, caplog):
    page = _page(tmp_path)
    monkeypatch.setenv("SETUP_PASSWORD_HASH", auth.hash_password("from docker 123"))
    _locked(monkeypatch, "setup-page.json")
    with caplog.at_level(logging.ERROR):
        for _ in range(5):
            page.settings()
    assert sum("setup-page.json" in r.getMessage() or "settings" in r.getMessage() for r in caplog.records) == 1


def test_the_health_check_reads_the_status_file_the_bridge_writes(tmp_path):
    from caltopo_tak_bridge.__main__ import _status_path
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {"host": "x", "channels": {"main": {}}},
                                                          "status_file": "x.json"}), encoding="utf-8")
    (tmp_path / "config.local.yaml").write_text(yaml.safe_dump({"status_file": ""}), encoding="utf-8")
    cfg = load_config(tmp_path / "config.yaml", check=False)
    assert Path(cfg["status_file"]) == _status_path(tmp_path / "config.yaml") == tmp_path / "status.json"


# --- the Windows script and builds -----------------------------------------------------------------------

def test_the_windows_page_listens_on_this_computer_unless_others_were_allowed():
    text = PS1.read_text(encoding="utf-8")
    assert '--listen $(Get-PageListen)' in text and "--listen (Get-PageListen)" in text
    fn = text[text.index("function Get-PageListen"):text.index("function Show-PageFingerprint")]
    assert "'127.0.0.1'" in fn and "$FirewallRule" in fn


def test_install_needs_a_page_password_and_shows_its_fingerprint():
    text = PS1.read_text(encoding="utf-8")
    install = text[text.index("function Invoke-Install"):text.index("function Invoke-Uninstall")]
    assert install.index("Test-PagePassword") < install.index("Stop-ScheduledTask")
    assert "Show-PageFingerprint" in install
    assert "Show-PageFingerprint" in text[text.index("function Invoke-Status"):]


def test_only_ready_built_packages_are_installed():
    for f in (PS1, ROOT / "Dockerfile", ROOT / ".github" / "workflows" / "tests.yml"):
        lines = [ln for ln in f.read_text(encoding="utf-8").splitlines()
                 if re.search(r"pip install (-|\"|\S+\.)", ln) and not ln.lstrip().startswith("#")]
        assert lines and all("--only-binary=:all:" in ln for ln in lines), f


def test_the_workflow_and_compose_files_are_valid_yaml():
    """An unquoted "--only-binary=:all: -r" in the workflow is a YAML error: GitHub ran no tests at all."""
    for f in (ROOT / ".github" / "workflows" / "tests.yml", ROOT / "docker-compose.yml"):
        assert isinstance(yaml.safe_load(f.read_text(encoding="utf-8")), dict), f
