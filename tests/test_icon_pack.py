"""The CalTopo icon set the bridge comes with, and the setup page's Icons screen: the downloads, putting the data
package on TAK Server, and sending it to one TAK user."""
import asyncio
import hashlib
import io
import json
import os
import re
import ssl
import struct
import time
import xml.etree.ElementTree as ET
import zipfile

import pytest
import yaml
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from caltopo_tak_bridge import icons
from caltopo_tak_bridge.bridge import Bridge
from caltopo_tak_bridge.config import load_config
from caltopo_tak_setup import auth, iconpack
from caltopo_tak_setup import web as w

from .test_outages import _server_ctx, certs, needs_openssl  # noqa: F401  (certs is a fixture)


def _set_zip() -> zipfile.ZipFile:
    return zipfile.ZipFile(io.BytesIO(iconpack.iconset_bytes()))


def test_the_icon_set_holds_every_icon_the_bridge_names_in_the_form_atak_and_cloudtak_read():
    """ATAK and CloudTAK find a picture by its bare file name in iconset.xml, kept in a folder named for its
    group. The bridge names icons as <uid>/CalTopo/<name>.png, so all three have to agree."""
    s = icons.caltopo_set()
    with _set_zip() as z:
        names = z.namelist()
        root = ET.fromstring(z.read("iconset.xml"))
        pngs = {n for n in names if n.endswith(".png")}
        for n in pngs:
            d = z.read(n)
            assert d[:8] == b"\x89PNG\r\n\x1a\n" and d[12:16] == b"IHDR"
            assert struct.unpack(">II", d[16:24]) == (64, 64)
    assert root.get("uid") == s["uid"] and root.get("defaultGroup") == s["group"] == "CalTopo"
    assert root.get("skipResize") == "false"            # ATAK squeezes the pictures square without it
    listed = [i.get("name") for i in root.iter("icon")]
    assert all("/" not in n for n in listed) and len(listed) == len(set(listed)) == 572
    assert pngs == {f"CalTopo/{n}" for n in listed}
    expected = set(s["symbols"].values()) | {f"{sh}-{c}" for sh in s["shapes"] for c in s["palette"]}
    assert {n[:-4] for n in listed} == expected
    assert all(n == "iconset.xml" or n.startswith("CalTopo/") for n in names)


def test_the_data_package_is_the_same_every_time_and_holds_the_icon_set():
    a, b = iconpack.package_bytes(), iconpack.package_bytes()
    assert a == b                                      # same sha256, so TAK Server and devices see one file
    with zipfile.ZipFile(io.BytesIO(a)) as z:
        assert sorted(z.namelist()) == ["CalTopo-iconset.zip", "MANIFEST/manifest.xml"]
        m = ET.fromstring(z.read("MANIFEST/manifest.xml"))
        assert m.get("version") == "2"
        params = {p.get("name"): p.get("value") for p in m.iter("Parameter")}
        assert params == {"uid": iconpack.PACKAGE_UID, "name": "CalTopo icons", "onReceiveDelete": "true"}
        assert [c.get("zipEntry") for c in m.iter("Content")] == ["CalTopo-iconset.zip"]
        assert z.read("CalTopo-iconset.zip") == iconpack.iconset_bytes()


def test_the_transfer_request_is_well_formed_whatever_the_callsign():
    cot = iconpack.transfer_cot({"host": "tak.example.org", "api_port": 8443}, 'A "B" <C> & D', "ab" * 32, 1234)
    e = ET.fromstring(cot)
    assert e.get("type") == "b-f-t-r"
    fs = e.find("detail/fileshare")
    assert fs.get("senderUrl") == "https://tak.example.org:8443/Marti/sync/content?hash=" + "ab" * 32
    assert (fs.get("sha256"), fs.get("sizeInBytes"), fs.get("filename")) == ("ab" * 32, "1234", "CalTopo-icons.zip")
    assert e.find("detail/marti/dest").get("callsign") == 'A "B" <C> & D'


@pytest.mark.parametrize("bad", ["", " ", "x" * 65, "a\nb", "a<b", 'a"b', "a\x00b"])
def test_a_callsign_that_isnt_one_is_refused_before_anything_connects(bad):
    with pytest.raises(iconpack.IconPackError, match="callsign"):
        asyncio.run(iconpack.send({"host": "127.0.0.1", "port": 9, "api_port": 9}, {}, None, bad))


class FakeTak:
    """TAK Server's web port (missionquery, missionupload) and streaming port, both asking for a client
    certificate signed by the test certificate authority."""

    def __init__(self, certs, already=False, upload_status=200):
        self.certs, self.already, self.upload_status = certs, already, upload_status
        self.uploads, self.queries, self.cot = [], [], []

    async def query(self, r):
        self.queries.append(dict(r.query))
        if self.already:
            return web.Response(text=f"https://x/Marti/sync/content?hash={r.query['hash']}")
        return web.Response(status=404, text="File not found")

    async def upload(self, r):
        form = await r.post()
        f = form["assetfile"]
        self.uploads.append({"query": dict(r.query), "filename": f.filename, "data": f.file.read(),
                             "peer": r.transport.get_extra_info("peercert")})
        if self.upload_status != 200:
            return web.Response(status=self.upload_status, text="<html><body>Forbidden thing</body></html>")
        return web.Response(text="https://x/Marti/sync/content?hash=abc")

    async def stream(self, reader, writer):
        data = b""
        try:
            while not data.endswith(b"</event>"):
                chunk = await asyncio.wait_for(reader.read(65536), 5)
                if not chunk:
                    break
                data += chunk
        finally:
            self.cot.append(data)
            writer.close()

    async def __aenter__(self):
        app = web.Application(client_max_size=8 * 1024 * 1024)
        app.router.add_get("/Marti/sync/missionquery", self.query)
        app.router.add_post("/Marti/sync/missionupload", self.upload)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0, ssl_context=_server_ctx(self.certs))
        await site.start()
        self.api_port = site._server.sockets[0].getsockname()[1]
        self.server = await asyncio.start_server(self.stream, "127.0.0.1", 0, ssl=_server_ctx(self.certs))
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *a):
        self.server.close()
        await self.runner.cleanup()

    def cfg(self, with_cert=True):
        ch = {"cert_file": str(self.certs / "caltopo.pem"), "key_file": str(self.certs / "caltopo.key")} if with_cert else {}
        return {"host": "localhost", "port": self.port, "api_port": self.api_port, "ca_file": str(self.certs / "tak-ca.pem"),
                "verify_hostname": True, "strict_x509": False}, ch


@needs_openssl
def test_putting_it_on_tak_server_asks_first_and_uploads_only_when_missing(certs):  # noqa: F811
    async def go():
        async with FakeTak(certs) as t:
            tak, ch = t.cfg()
            sha, size, there = await iconpack.upload(tak, ch, None)
            assert not there and len(t.uploads) == 1
            up = t.uploads[0]
            assert up["data"] == iconpack.package_bytes() and hashlib.sha256(up["data"]).hexdigest() == sha == t.queries[0]["hash"]
            assert up["filename"] == "CalTopo-icons.zip" and size == len(up["data"])
            assert up["query"] == {"hash": sha, "filename": "CalTopo-icons.zip", "creatorUid": iconpack.SENDER_UID}
            t.already = True
            assert (await iconpack.upload(tak, ch, None))[2] is True and len(t.uploads) == 1   # no second copy
    asyncio.run(go())


@needs_openssl
def test_tak_server_turning_the_upload_away_is_said_plainly(certs):  # noqa: F811
    async def go():
        async with FakeTak(certs, upload_status=403) as t:
            with pytest.raises(iconpack.IconPackError, match=r"^TAK Server answered 403 Forbidden thing$"):
                await iconpack.upload(*t.cfg(), None)
            with pytest.raises(iconpack.IconPackError, match="no certificate yet"):
                await iconpack.upload(*t.cfg(with_cert=False), None)
            tak, ch = t.cfg()
            ch = {"cert_file": str(certs / "takserver.pem"), "key_file": str(certs / "takserver.key")}
            tak["ca_file"] = ""                    # the system's authorities don't know the test TAK Server
            with pytest.raises(iconpack.IconPackError, match="(?i)certificate"):
                await iconpack.upload(tak, ch, None)
    asyncio.run(go())


@needs_openssl
def test_sending_to_a_tak_user_puts_it_on_tak_server_then_addresses_that_callsign(certs):  # noqa: F811
    async def go():
        async with FakeTak(certs) as t:
            tak, ch = t.cfg()
            await iconpack.send(tak, ch, None, "  Medic 1 ")
            for _ in range(50):
                if t.cot:
                    break
                await asyncio.sleep(0.05)
            assert len(t.uploads) == 1
            e = ET.fromstring(t.cot[0])
            assert e.get("type") == "b-f-t-r" and e.find("detail/marti/dest").get("callsign") == "Medic 1"
            fs = e.find("detail/fileshare")
            sha = hashlib.sha256(iconpack.package_bytes()).hexdigest()
            assert fs.get("sha256") == sha
            assert fs.get("senderUrl") == f"https://localhost:{t.api_port}/Marti/sync/content?hash={sha}"
    asyncio.run(go())


def _page(tmp_path, tak=None):
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": tak or {"host": "x", "channels": {"main": {}}}}),
                                          encoding="utf-8")
    (tmp_path / "setup-page.json").write_text(json.dumps({"password_hash": auth.hash_password("correct horse 1")}))
    page = w.Page(tmp_path / "config.yaml")
    return page, auth.password_tag(page.settings()["password_hash"])


def test_the_icons_screen_downloads_and_the_on_off_switch(tmp_path):
    page, tag = _page(tmp_path)

    async def go():
        async with TestClient(TestServer(w.make_app(page))) as c:
            r = await c.get("/icons/CalTopo-iconset.zip", allow_redirects=False)
            assert r.status in (302, 303) and "/login" in r.headers["Location"]      # signed out: nothing
            s = c.server.app[w.SESSIONS]
            tok = s.start("t", tag)
            c.session.cookie_jar.update_cookies({w.COOKIE: tok})
            html = await (await c.get("/icons")).text()
            assert "572 icons" in html and '<input type="checkbox" name="caltopo_icons" checked>' in html
            r = await c.get("/icons/CalTopo-iconset.zip")
            assert r.status == 200 and await r.read() == iconpack.iconset_bytes()
            assert r.headers["Content-Disposition"] == 'attachment; filename="CalTopo-iconset.zip"'
            r = await c.get("/icons/CalTopo-icons.zip")
            assert r.status == 200 and await r.read() == iconpack.package_bytes()
            assert (await c.get("/icons/..%2Fconfig.yaml")).status == 404
            assert (await c.get("/icons/secrets.json")).status == 404
            origin = {"Origin": f"http://{c.server.host}:{c.server.port}"}
            r = await c.post("/icons", data={"csrf": s.get(tok, tag)["csrf"]}, headers=origin, allow_redirects=False)
            assert r.status == 302
            assert page.cfg()["tak"]["caltopo_icons"] is False
            r = await c.post("/icons", data={"csrf": "wrong", "caltopo_icons": "on"}, headers=origin, allow_redirects=False)
            assert page.cfg()["tak"]["caltopo_icons"] is False              # a made-up form changes nothing
            r = await c.post("/icons/send", data={"csrf": s.get(tok, tag)["csrf"], "channel": "main", "callsign": "a<b"},
                             headers=origin, allow_redirects=False)
            assert r.status == 302
            html = await (await c.get("/icons")).text()
            assert "Couldn&#x27;t send it: type the TAK user&#x27;s callsign" in html
    asyncio.run(go())


def test_the_icons_screen_offers_callsigns_the_bridge_heard_lately(tmp_path):
    import time
    page, tag = _page(tmp_path)
    (tmp_path / "status.json").write_text(json.dumps({"time": time.time(), "to_caltopo": {"users": [
        {"callsign": "Zulu"}, {"callsign": "alpha \"1\""}, {"callsign": ""}, "junk"]}}))
    assert w._seen_callsigns(page.cfg()) == ['alpha "1"', "Zulu"]
    html = asyncio.run(_get(page, tag, "/icons"))
    assert '<option value="alpha &quot;1&quot;"></option>' in html
    (tmp_path / "status.json").write_text(json.dumps({"time": time.time() - 3600, "to_caltopo": {"users": [{"callsign": "Old"}]}}))
    assert w._seen_callsigns(page.cfg()) == []                       # the bridge isn't running: an old list isn't offered


async def _get(page, tag, path):
    async with TestClient(TestServer(w.make_app(page))) as c:
        c.session.cookie_jar.update_cookies({w.COOKIE: c.server.app[w.SESSIONS].start("t", tag)})
        r = await c.get(path)
        assert r.status == 200
        return await r.text()


def test_settings_check_the_web_port():
    from caltopo_tak_bridge.config import DEFAULTS, merge, shape_problems
    assert any("tak.api_port" in p for p in shape_problems(merge(DEFAULTS, {"tak": {"api_port": 70000}})))
    assert not shape_problems(merge(DEFAULTS, {"tak": {"api_port": "8443"}}))


def test_the_tool_that_builds_the_icon_set_refuses_anything_unexpected(tmp_path):
    """tools/make_caltopo_iconset.py turns CloudTAK's download into the shipped set, and stops on anything that
    isn't exactly the CalTopo icons: a missing or extra icon, a file outside the folder, something that isn't a PNG."""
    import subprocess
    import sys
    from .test_outages import ROOT
    with _set_zip() as z:
        listed = [i.get("name") for i in ET.fromstring(z.read("iconset.xml")).iter("icon")]
        pics = {n: z.read(f"CalTopo/{n}") for n in listed}

    def build(name, mutate=None):
        xml = ('<?xml version="1.0"?><iconset version="1" name="CalTopo" uid="' + icons.caltopo_set()["uid"] + '">'
               + "".join(f'<icon name="CalTopo/{n}" type2525b="a-f-G"/>' for n in listed) + "</iconset>")
        files = {"iconset.xml": xml.encode(), **{f"CalTopo/{n}": d for n, d in pics.items()}}
        if mutate:
            mutate(files)
        p = tmp_path / name
        with zipfile.ZipFile(p, "w") as out:
            for k, v in files.items():
                out.writestr(k, v)
        return p

    def run(src):
        out = tmp_path / "out.zip"
        r = subprocess.run([sys.executable, "-I", str(ROOT / "tools" / "make_caltopo_iconset.py"), str(src), str(out)],
                           capture_output=True, text=True)
        return r.returncode, out

    code, out = run(build("good.zip"))
    assert code == 0 and out.read_bytes() == iconpack.iconset_bytes()      # the shipped set, byte for byte
    for name, mutate in {
        "missing.zip": lambda f: f.pop("CalTopo/aed.png"),
        "extra.zip": lambda f: f.__setitem__("CalTopo/evil.png", pics["aed.png"]),
        "outside.zip": lambda f: f.__setitem__("../x.png", pics["aed.png"]),
        "notpng.zip": lambda f: f.__setitem__("CalTopo/aed.png", b"GIF89a" + b"\0" * 40),
    }.items():
        (tmp_path / "out.zip").unlink(missing_ok=True)
        code, out = run(build(name, mutate))
        assert code != 0 and not out.exists(), name
    assert re.fullmatch(r"[0-9a-f-]{36}", iconpack.PACKAGE_UID)


def test_a_new_web_port_doesnt_reconnect_tak_but_the_icon_switch_does(tmp_path):
    """tak.api_port is only used by the Icons screen, so saving it there mustn't drop and rebuild the bridge's TAK
    connections. Turning the CalTopo icon set on or off has to: the markers are sent again with the new icons."""
    path = tmp_path / "config.yaml"
    data = {"tak": {"host": "x", "channels": {"main": {}}}}
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    b = Bridge(load_config(path, check=False))

    async def after(change):
        change(data["tak"])
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        later = time.time() + 5
        os.utime(path, (later, later))
        try:
            return await asyncio.wait_for(b._watch_once(), 5)
        except asyncio.TimeoutError:
            return False

    assert asyncio.run(after(lambda t: t.update(api_port=8444))) is False
    assert b.cfg["tak"]["api_port"] == 8444 and not b.reconnect.is_set()
    assert asyncio.run(after(lambda t: t.update(caltopo_icons=False))) is True and b.reconnect.is_set()
