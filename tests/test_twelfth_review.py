"""The twelfth review: a CalTopo secret copied short, odd CalTopo answers, saved passwords moved from
Windows, items CalTopo keeps turning down, buttons pressed over and over, and certificate files."""
import asyncio
import json
import logging
import sys

import pytest
import yaml
from aiohttp.test_utils import TestClient, TestServer

from caltopo_tak_bridge import fromtak
from caltopo_tak_bridge.caltopo import CalTopoClient, CalTopoError, CalTopoRefused, MapCache
from caltopo_tak_bridge.config import DEFAULTS, ConfigError, load_config, map_settings, merge
from caltopo_tak_bridge.secrets import SecretStore
from caltopo_tak_setup import auth, certs
from caltopo_tak_setup import web as w

from .test_fromtak import marker


def test_a_secret_copied_short_is_said_in_words_not_a_python_error():
    """Before, a secret with a character missing made the Maps screen fail with an error page, and every map
    in the bridge stuck at "error" with a long Python report in the log every minute."""
    c = CalTopoClient("https://caltopo.com", "ABC12", "CRED1", "not base64!")
    with pytest.raises(CalTopoRefused) as e:
        c._params("GET", "/api/v1/map/ABC12/since/0")
    assert "isn't in the right form" in str(e.value)


@pytest.mark.parametrize("answer", [None, [], "x", {"features": {}}, {"features": "x"}])
def test_a_map_list_of_the_wrong_shape_is_a_calTopo_problem(answer):
    c = CalTopoClient("https://caltopo.com", "ABC12")

    async def fake(method, path, body=None):
        return answer
    c.request = fake
    with pytest.raises(CalTopoError):
        asyncio.run(c.list_maps())


def test_odd_entries_in_the_map_list_are_skipped():
    c = CalTopoClient("https://caltopo.com", "ABC12")
    good = {"id": "MAP01", "properties": {"class": "CollaborativeMap", "title": "Search", "updated": 5}}

    async def fake(method, path, body=None):
        return {"features": [None, "x", 5, {"properties": []}, {"id": ["x"], "properties": {"class": "CollaborativeMap"}},
                             {"id": "MAP02", "properties": {"class": "CollaborativeMap", "title": 7, "updated": "soon"}},
                             good]}
    c.request = fake
    got = asyncio.run(c.list_maps())
    assert [m["id"] for m in got] == ["MAP01", "MAP02"] and got[1]["title"] == "7" and got[1]["updated"] == 0


def test_an_odd_time_on_a_live_track_doesnt_stop_the_map():
    m = MapCache("M")
    track = {"id": "a", "properties": {"class": "LiveTrack", "title": "T"},
             "geometry": {"type": "LineString", "incremental": True, "coordinates": [[-86, 36, 0, "x"]]}}
    m.apply({"state": {"features": [track]}}, full=True)
    nxt = dict(track, geometry={"type": "LineString", "incremental": True, "coordinates": [[-86.1, 36.1, 0, 5]]})
    m.apply({"state": {"features": [nxt]}})                 # used to raise TypeError
    assert len(m.features["LiveTrack/a"]["geometry"]["coordinates"]) == 2


@pytest.mark.parametrize("team, ok", [("ABC12", True), ("abc-12_X", True), ("../acct", False), ("a/b", False)])
def test_the_account_id_cant_reach_other_caltopo_addresses(tmp_path, team, ok):
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"caltopo": {"team_id": team},
                                                          "tak": {"host": "x", "channels": {"main": {}}}}))
    if ok:
        load_config(tmp_path / "config.yaml")
    else:
        with pytest.raises(ConfigError, match="team_id is letters, digits, dashes and underscores only"):
            load_config(tmp_path / "config.yaml")


@pytest.mark.skipif(sys.platform == "win32", reason="on Windows a dpapi: value is read, not left out")
def test_passwords_saved_on_windows_are_left_out_elsewhere_with_a_clear_note(tmp_path, caplog):
    """Settings copied from the Windows computer to Docker: its saved passwords are locked to that computer.
    Before, the bridge stopped at start (and Docker restarted it over and over) and the CalTopo screen failed."""
    (tmp_path / "secrets.json").write_text(json.dumps({"values": {"CALTOPO_CREDENTIAL_SECRET": "dpapi:AAAA",
                                                                  "OTHER": "plain:yes"}}))
    st = SecretStore(tmp_path)
    with caplog.at_level(logging.ERROR):
        assert st.get("CALTOPO_CREDENTIAL_SECRET", environ={}) == ""
    assert "saved on a Windows computer" in caplog.text
    assert st.names() == {"OTHER"}                          # the page doesn't call it saved


@pytest.mark.parametrize("text", ["{not json", "[1, 2]", '{"values": [1]}', '{"values": {"A": 5}}'])
def test_a_damaged_saved_passwords_file_doesnt_stop_anything(tmp_path, text):
    (tmp_path / "secrets.json").write_text(text)
    st = SecretStore(tmp_path)
    assert st.get("A", environ={}) == "" and st.names() == set()
    st.set({"A": "new"})                                    # saving again makes it afresh
    assert st.get("A", environ={}) == "new"


class _Refusing:
    signed = True

    def __init__(self):
        self.posts = 0

    async def request(self, method, path, body=None):
        self.posts += 1
        raise CalTopoRefused("CalTopo refused the request (403): no edit rights")

    async def since(self, mid, ts):
        return {"state": {"features": []}}


def _fromtak(tmp_path):
    cfg = merge(DEFAULTS, {"tak": {"host": "x", "channels": {"main": {}}}})
    cfg["maps"] = [{"id": "MAP01", "title": "T", "send_tak_items": True, "tak_items_folder": ""}]
    ft = fromtak.FromTak(cfg, tmp_path)
    ft.maps = [map_settings(cfg, m) for m in cfg["maps"]]
    ft.client = _Refusing()
    return ft


def test_an_item_caltopo_turned_down_isnt_sent_again_unchanged(tmp_path):
    ft = _fromtak(tmp_path)
    item = fromtak.parse(marker())

    async def go():
        await ft._apply(item.uid, "main", item)
        await ft._apply(item.uid, "main", item)            # TAK sent it again, unchanged
        await ft._apply(item.uid, "main", fromtak.parse(marker(name="Moved")))   # changed: tried again
    asyncio.run(go())
    assert ft.client.posts == 2


def test_items_turned_down_over_and_over_slow_the_writes_down(tmp_path):
    """Without edit rights on the map, every item drawn in TAK was turned down, up to 5 a second, for ever."""
    ft = _fromtak(tmp_path)
    for i in range(12):
        ft.on_cot("main", marker(uid=f"M-{i}"))
    waits = []

    async def fail(err):
        waits.append(str(err))
        await asyncio.sleep(3600)
    ft.backoff.fail = fail

    async def go():
        t = asyncio.create_task(ft.run())
        await asyncio.sleep(2.6)
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass
    asyncio.run(go())
    assert ft.client.posts == fromtak.REFUSED_IN_A_ROW and len(waits) == 1 and "turned down" in waits[0]
    assert len(ft.pending) == 12 - fromtak.REFUSED_IN_A_ROW          # the rest wait for after the back-off


def _signed_in(tmp_path, data=None):
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(data or {"tak": {"host": "x", "channels": {"main": {}}}}))
    (tmp_path / "setup-page.json").write_text(json.dumps({"password_hash": auth.hash_password("correct horse 1")}))
    page = w.Page(tmp_path / "config.yaml")
    return page, auth.password_tag(page.settings()["password_hash"])


async def _post(c, page, tag, path, data):
    s = c.server.app[w.SESSIONS]
    tok = s.start("t", tag)
    c.session.cookie_jar.update_cookies({w.COOKIE: tok})
    host = f"http://{c.server.host}:{c.server.port}"
    r = await c.post(path, data={"csrf": s.get(tok, tag)["csrf"], **data}, headers={"Origin": host}, allow_redirects=False)
    assert r.status == 302
    return page.flashes.pop(tok, [])


def test_test_buttons_pressed_over_and_over_dont_flood_the_servers(tmp_path):
    page, tag = _signed_in(tmp_path, {"tak": {"host": "x", "channels": {}}})

    async def go():
        async with TestClient(TestServer(w.make_app(page))) as c:
            first = await _post(c, page, tag, "/tak/test", {})
            again = await _post(c, page, tag, "/tak/test", {})
            return first, again
    first, again = asyncio.run(go())
    assert "no connections to test" in first[0][1] and "Wait a few seconds" in again[0][1]
    assert not page.too_soon("map-list") and page.too_soon("map-list")


def test_a_secret_with_a_piece_missing_isnt_saved(tmp_path):
    page, tag = _signed_in(tmp_path)

    async def go():
        async with TestClient(TestServer(w.make_app(page))) as c:
            return await _post(c, page, tag, "/caltopo", {"url": "https://caltopo.com", "team_id": "ABC12",
                                                          "cred_id": "CRED1", "cred_secret": "abc$%^"})
    flashes = asyncio.run(go())
    assert flashes[0][0] == "bad" and "isn't complete" in flashes[0][1]
    assert page.store.names() == set()


def test_a_damaged_page_settings_file_doesnt_break_the_page(tmp_path):
    page, _ = _signed_in(tmp_path)
    page.settings_file.write_text("{broken")

    async def go():
        async with TestClient(TestServer(w.make_app(page))) as c:
            r = await c.get("/login", allow_redirects=False)
            return r.status
    assert asyncio.run(go()) in (200, 302)


def test_a_key_without_a_password_given_one_says_so(tmp_path):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    import datetime as dt
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "bridge")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now).not_valid_after(now + dt.timedelta(days=30)).sign(key, hashes.SHA256()))
    pem = cert.public_bytes(serialization.Encoding.PEM)
    kp = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    with pytest.raises(certs.CertError, match="has no password"):
        certs.save_client(pem, "secret", tmp_path, "caltopo-main", key_data=kp, filename="b.pem")
    for i in range(6):                                     # copies left by earlier loads
        (tmp_path / f"caltopo-main.key.2026-12-0{i + 1}-120000.old").write_bytes(kp)
    certs.save_client(pem, "", tmp_path, "caltopo-main", key_data=kp, filename="b.pem")
    certs.save_client(pem, "", tmp_path, "caltopo-main", key_data=kp, filename="b.pem")
    left = sorted(x.name for x in tmp_path.glob("caltopo-main.key.*.old"))
    assert len(left) == certs.KEEP_OLD and "2026-12-01" not in " ".join(left)     # the oldest went first
