"""The thirty-sixth review: a long marker description that froze the bridge, forms posted with "Origin: null",
the Windows folders' owner and the startup tasks' rights, items blinking out of TAK, the bridge reporting
itself as a TAK user, and a track point dated in the future."""
import asyncio
import json
import time
from pathlib import Path

import yaml
from aiohttp.test_utils import TestClient, TestServer

from caltopo_tak_bridge import cot, icons, positions
from caltopo_tak_bridge.caltopo import MapCache
from caltopo_tak_bridge.config import DEFAULTS, map_settings, merge
from caltopo_tak_bridge.mapping import Mapper, Mover
from caltopo_tak_setup.web import Page, make_app

ROOT = Path(__file__).resolve().parents[1]


def test_a_long_description_is_checked_quickly():
    """A marker description of one long run of letters took seconds to check for keywords (minutes at 30 KB),
    and the bridge did nothing else meanwhile: TAK connections dropped and the setup page stopped answering."""
    for text in ("x " + "clos" * 8000, "x " + "block" * 8000, "bridge " + "clos" * 8000):
        started = time.perf_counter()
        icons.resolve("point", text)
        assert time.perf_counter() - started < 0.5
    # The keywords still work.
    assert icons.resolve("point", "Bridge closed") is not None
    assert icons.resolve("point", "closed road ahead") is not None
    assert icons.resolve("point", "Marker", ) is None


def _page(tmp_path, with_password=True):
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {"host": "x", "channels": {"main": {}}}}), encoding="utf-8")
    if with_password:
        from caltopo_tak_setup import auth
        (tmp_path / "setup-page.json").write_text(json.dumps({"password_hash": auth.hash_password("correct horse 1")}))
    return Page(tmp_path / "config.yaml")


def test_a_form_posted_with_origin_null_is_refused(tmp_path):
    """A sandboxed frame on another web site posts with "Origin: null" and no Referer. That was let through,
    so before a password was set, a web site open on the bridge's computer could choose it."""
    async def go():
        page = _page(tmp_path, with_password=False)
        async with TestClient(TestServer(make_app(page))) as c:
            r = await c.post("/first", data={"pw": "attacker pass 1", "again": "attacker pass 1"},
                             headers={"Origin": "null"}, allow_redirects=False)
            assert r.status == 403 and "reload" in await r.text()
            assert not page.settings().get("password_hash")
            r = await c.get("/first")
            # The page's own forms send their real Origin, so null never comes from the page itself, and a copy
            # kept from before the update (which posted with null) isn't reused.
            assert r.headers["Referrer-Policy"] == "same-origin" and r.headers["Cache-Control"] == "no-store"
    asyncio.run(go())


def test_the_pages_own_form_still_signs_in(tmp_path):
    async def go():
        async with TestClient(TestServer(make_app(_page(tmp_path)))) as c:
            host = f"{c.server.host}:{c.server.port}"
            r = await c.post("/login", data={"pw": "correct horse 1"}, headers={"Origin": f"http://{host}"},
                             allow_redirects=False)
            assert r.status == 302 and r.headers["Location"] == "/status"
    asyncio.run(go())


def _cfg(**tak):
    cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}, **tak}})
    cfg["maps"] = [{"id": "MAP01", "title": "T"}]
    return cfg


def test_items_stay_in_tak_between_sends():
    """Items are sent again only at each map check. With checks every 600 s (the setup page allows it), live
    tracks went stale after 5 minutes and were missing from TAK for half of every wait."""
    cfg = _cfg()
    m = Mapper(cfg, map_settings(cfg, cfg["maps"][0]))
    assert (m.stale, m.track_stale) == (600, 300)            # the defaults are unchanged
    cfg = _cfg()
    cfg["caltopo"]["update_seconds"] = 600
    m = Mapper(cfg, map_settings(cfg, cfg["maps"][0]))
    assert m.stale >= 1200 and m.track_stale >= 1200
    cfg = _cfg(resend_seconds=1800)
    m = Mapper(cfg, map_settings(cfg, cfg["maps"][0]))
    assert m.stale >= 3600 and m.track_stale >= 3600


def test_the_bridges_own_contact_isnt_reported_as_a_tak_user():
    """With announce on and two TAK connections, each heard the other's announce and made a CalTopo live track of it."""
    xml = cot.point(uid="caltopo-tak-bridge-main", cot_type="a-f-G-U-C", lat=36.1, lon=-86.7, callsign="CalTopo Bridge",
                    team="Cyan", stale_seconds=180)
    assert positions.parse_pli(xml) is None
    xml = xml.replace("caltopo-tak-bridge-main", "ANDROID-123")
    assert positions.parse_pli(xml) is not None                # a real TAK user still counts


def test_a_track_point_dated_in_the_future_doesnt_freeze_the_track():
    """One point with a wrong clock far ahead: every later point was dropped until the next full read, and the
    track counted as live (never stale) for as long as that point stayed last."""
    now = int(time.time() * 1000)
    future = now + 10 * 365 * 86400 * 1000
    c = MapCache("M")
    g0 = {"type": "LineString", "incremental": True,
          "coordinates": [[-86.7, 36.1, 0, now - 60000], [-86.7, 36.2, 0, future]]}
    c.apply({"state": {"features": [{"id": "t", "geometry": g0, "properties": {"class": "LiveTrack", "title": "t"}}]}},
            full=True)
    g1 = {"type": "LineString", "incremental": True, "coordinates": [[-86.7, 36.3, 0, now]]}
    c.apply({"state": {"features": [{"id": "t", "geometry": g1, "properties": {"class": "LiveTrack"}}]}})
    assert c.features["LiveTrack/t"]["geometry"]["coordinates"][-1][3] == now
    # CalTopo sends the future point again with each change: it is held once, not added every time.
    for later in (now + 1000, now + 2000):
        g = {"type": "LineString", "incremental": True,
             "coordinates": [[-86.7, 36.2, 0, future], [-86.7, 36.4, 0, later]]}
        c.apply({"state": {"features": [{"id": "t", "geometry": g, "properties": {"class": "LiveTrack"}}]}})
    times = [p[3] for p in c.features["LiveTrack/t"]["geometry"]["coordinates"]]
    assert times.count(future) == 1 and times[-2:] == [now + 1000, now + 2000]
    g = {"type": "LineString", "incremental": True, "coordinates": [[-86.7, 36.5, 0, True]]}
    c.apply({"state": {"features": [{"id": "t", "geometry": g, "properties": {"class": "LiveTrack"}}]}})
    assert c.features["LiveTrack/t"]["geometry"]["coordinates"][-1][3] == now + 2000   # true isn't a time

    mv = Mover()
    assert mv.last_moved("k", [-86.7, 36.2, 0, future]) is None        # a wrong clock isn't "just moved"
    assert mv.last_moved("k", [-86.7, 36.2, 0, now]) == now / 1000.0


def test_the_windows_install_sets_owners_and_drops_extra_rights():
    """The folders' owner could give itself access again; the tasks shared Local Service with every other service
    and kept the right to act as another account."""
    ps = (ROOT / "deploy" / "windows" / "CaltopoBridge.ps1").read_text(encoding="utf-8")
    assert "-ProcessTokenSidType Unrestricted -RequiredPrivilege 'SeChangeNotifyPrivilege'" in ps
    # Each folder's access list is made from nothing and owned by Administrators, so nothing an older install or
    # anyone else left stays (icacls /grant:r kept other accounts' entries, Local Service's among them).
    assert "SetAccessRuleProtection($true, $false)" in ps and "SetOwner((New-Object Security.Principal.SecurityIdentifier 'S-1-5-32-544'))" in ps
    assert "/grant:r" not in ps and "S-1-5-19=Modify" not in ps
    # A file the bridge makes is owned by Local Service: OWNER RIGHTS stops its owner changing who may read it.
    assert "'S-1-3-4=Synchronize'" in ps
    # icacls /C reports success even when it fails, so it isn't used where a failure must stop the install.
    assert not [ln for ln in ps.splitlines() if "icacls" in ln and "/C" in ln]

    def body(name):
        return ps[ps.index(f"function {name}"):]

    setup = body("Invoke-Setup")[:body("Invoke-Setup").index("\nfunction Ask-Firewall")]
    install = body("Invoke-Install")[:body("Invoke-Install").index("\nfunction")]
    # The code folder is locked before anything runs from it as Administrator.
    for part in (setup, install):
        assert part.index("Lock-BridgeDir") < part.index("Install-Libraries")
    assert setup.index("Assert-SafeParents") < setup.index("Lock-BridgeDir")
    # A refused install leaves what is running as it was: the checks come before anything is stopped.
    assert install.index("Assert-SafeParents") < install.index("Stop-ScheduledTask")
    assert install.index("Assert-DataDirOwner") < install.index("Stop-ScheduledTask")
    # The settings folder is opened to the tasks after they are made, so their own IDs exist, and if that
    # fails the tasks are turned off instead of starting at the next boot.
    assert install.index("Register-ScheduledTask -TaskName $PageTask") < install.index("Lock-DataDir")
    assert "Disable-ScheduledTask" in install[install.index("Lock-DataDir"):]


# --- found by a second, fresh review ------------------------------------------------------------------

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


def test_a_certificate_swap_that_fails_part_way_leaves_the_pair_in_use(tmp_path, monkeypatch):
    """The live files were moved aside, then the new ones moved in. If the key's move failed (a virus scanner
    holding it open on Windows), the new certificate was in place with no key at all, and the page showed a
    bare error 500. Now the certificate already swapped is put back, and the page gets a plain message."""
    import pytest
    from caltopo_tak_setup import certs
    pem, kp = _pem_pair("first")
    certs.save_client(pem, "", tmp_path, "caltopo-main", key_data=kp, filename="a.pem")
    before = {n: (tmp_path / n).read_bytes() for n in ("caltopo-main.pem", "caltopo-main.key")}
    real = certs.replace

    def refuse_key(src, dst):
        if str(dst).endswith(".key"):
            raise PermissionError(13, "The process cannot access the file because it is being used by another process")
        real(src, dst)
    monkeypatch.setattr(certs, "replace", refuse_key)
    pem2, kp2 = _pem_pair("second")
    with pytest.raises(certs.CertError, match="the one in use is unchanged"):
        certs.save_client(pem2, "", tmp_path, "caltopo-main", key_data=kp2, filename="b.pem")
    assert {n: (tmp_path / n).read_bytes() for n in before} == before          # the old pair, matching, in place
    assert not list(tmp_path.glob("*.new")) and not list(tmp_path.glob("*.back"))
    monkeypatch.setattr(certs, "replace", real)
    certs.save_client(pem2, "", tmp_path, "caltopo-main", key_data=kp2, filename="b.pem")
    assert (tmp_path / "caltopo-main.pem").read_bytes() == pem2              # a later try works


def test_removing_a_connection_keeps_a_certificate_placed_by_hand(tmp_path):
    """Remove deleted any certificate in certs/, such as config.example.yaml's certs/caltopo.pem and .key that a
    user put there themselves. Only the files the page made (caltopo-<name>.pem and .key) are taken off now."""
    from caltopo_tak_setup import auth
    from caltopo_tak_setup import web as w
    certs_dir = tmp_path / "certs"
    certs_dir.mkdir()
    for n in ("caltopo.pem", "caltopo.key", "caltopo-two.pem", "caltopo-two.key"):
        (certs_dir / n).write_text("x")
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {"host": "x", "channels": {
        "main": {"cert_file": "certs/caltopo.pem", "key_file": "certs/caltopo.key"},
        "two": {"cert_file": "certs/caltopo-two.pem", "key_file": "certs/caltopo-two.key"}}}}), encoding="utf-8")
    (tmp_path / "setup-page.json").write_text(json.dumps({"password_hash": auth.hash_password("correct horse 1")}))
    page = Page(tmp_path / "config.yaml")

    class Req(dict):
        app = {w.PAGE: page}
    for name in ("main", "two"):
        try:
            asyncio.run(w.tak_channel_remove(Req(form={"name": name}, token="t")))
        except w.web.HTTPFound:   # the redirect back to the TAK screen
            pass
    assert sorted(p.name for p in certs_dir.iterdir()) == ["caltopo.key", "caltopo.pem"]


def test_the_readme_and_page_say_the_connect_key_is_seen_by_map_viewers():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "Keep the connect key to yourself" not in readme
    assert "isn't a secret from anyone who can open your maps" in readme
    page = (ROOT / "caltopo_tak_setup" / "web.py").read_text(encoding="utf-8")
    assert "isn't a secret from anyone who can open your" in page


def test_a_callsign_cant_make_up_a_log_line(tmp_path):
    """A TAK callsign holding a Unicode line break (U+2028) showed on the Log screen as a second, made-up line."""
    from caltopo_tak_setup import web as w
    fake = "A\u2028\u0085\u202e2026-12-19 10:00:00 INFO setup-page: signed in from 10.9.9.9"
    xml = cot.point(uid="ANDROID-9", cot_type="a-f-G-U-C", lat=36.1, lon=-86.7, callsign=fake, team="Cyan",
                    stale_seconds=180)
    pli = positions.parse_pli(xml)
    assert "\u2028" not in pli.callsign and "\u0085" not in pli.callsign and "\u202e" not in pli.callsign
    assert positions.parse_pli(xml.replace(fake, "\u00c9quipe \u4e2d 1")).callsign == "\u00c9quipe \u4e2d 1"   # real names kept
    log = tmp_path / "bridge.log"
    log.write_text(f"line one {fake}\nline two\n", encoding="utf-8")
    assert len(w._tail(log)) == 2
