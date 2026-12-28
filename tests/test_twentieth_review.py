"""The twentieth review (a deep dive): a map added by ID going to a TAK connection that doesn't exist, list-maps
printing a Python error, an unchecked download on Windows, saving with nothing new making the bridge reconnect,
and the CalTopo screen's Test and wording for the normal case of no account."""
import asyncio
import json
import os

import yaml
from aiohttp.test_utils import TestClient, TestServer

from caltopo_tak_bridge import __main__ as cli
from caltopo_tak_bridge.config import load_config, validate
from caltopo_tak_bridge.secrets import SecretStore
from caltopo_tak_setup import auth
from caltopo_tak_setup import web as w

from .test_outages import ROOT


def _signed_in(tmp_path, data):
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    (tmp_path / "setup-page.json").write_text(json.dumps({"password_hash": auth.hash_password("correct horse 1")}))
    page = w.Page(tmp_path / "config.yaml")
    return page, auth.password_tag(page.settings()["password_hash"])


async def _post(page, tag, path, data):
    async with TestClient(TestServer(w.make_app(page))) as c:
        s = c.server.app[w.SESSIONS]
        tok = s.start("t", tag)
        c.session.cookie_jar.update_cookies({w.COOKIE: tok})
        r = await c.post(path, data={"csrf": s.get(tok, tag)["csrf"], **data},
                         headers={"Origin": f"http://{c.server.host}:{c.server.port}"}, allow_redirects=False)
        assert r.status == 302
        return page.flashes.pop(tok, [])


def test_a_map_added_by_id_goes_to_a_connection_that_exists(tmp_path):
    """Before: a map added by its ID went out on a TAK connection called "main". With the only connection named
    anything else, the bridge couldn't use the new settings and quietly kept the old ones, while the Maps
    screen said "Saved"."""
    (tmp_path / "c.pem").write_text("x")
    page, tag = _signed_in(tmp_path, {"tak": {"host": "tak.example.org", "ca_file": str(tmp_path / "c.pem"),
                                              "channels": {"sar": {"cert_file": str(tmp_path / "c.pem")}}}})
    asyncio.run(_post(page, tag, "/maps", {"add_id": "ABC123", "add_title": "Search"}))
    cfg = load_config(tmp_path / "config.yaml", check=False)
    assert validate(cfg) == [] and cfg["maps"][0]["channel"] == "sar"
    # Saving the Maps screen again keeps it on a connection that exists.
    asyncio.run(_post(page, tag, "/maps", {"follow": "ABC123", "m.ABC123.title": "Search"}))
    cfg = load_config(tmp_path / "config.yaml", check=False)
    assert validate(cfg) == [] and cfg["maps"][0]["channel"] == "sar"


def test_list_maps_says_what_is_wrong_instead_of_a_python_error(tmp_path, capsys):
    """Before: with no account connected (or CalTopo out of reach), list-maps ended in a Python traceback."""
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {"host": "x", "channels": {"main": {}}}}), encoding="utf-8")
    assert cli.main(["list-maps", "-c", str(tmp_path / "config.yaml")]) == 1
    assert "Couldn't read the list of maps: no team ID is set" in capsys.readouterr().err


def test_saving_with_nothing_new_leaves_the_saved_passwords_alone(tmp_path):
    """Before: every Save on the CalTopo screen rewrote secrets.json even with both boxes left empty, and the
    bridge took that as new passwords and reconnected to CalTopo and every TAK connection."""
    store = SecretStore(tmp_path)
    store.set({"CALTOPO_CREDENTIAL_ID": "abc"})
    before = os.stat(store.file).st_mtime_ns
    store.set({"CALTOPO_CREDENTIAL_ID": "", "CALTOPO_CREDENTIAL_SECRET": ""})
    assert os.stat(store.file).st_mtime_ns == before and store.get("CALTOPO_CREDENTIAL_ID") == "abc"


def test_the_caltopo_test_without_an_account_is_not_a_failure(tmp_path):
    """Before: with no account connected (the normal case for maps added by ID), Test said "CalTopo test failed"."""
    page, tag = _signed_in(tmp_path, {"tak": {"host": "x", "channels": {"main": {}}}})
    flashes = asyncio.run(_post(page, tag, "/caltopo/test", {}))
    assert flashes and flashes[0][0] == "info" and "nothing to sign in to" in flashes[0][1]


def test_the_account_id_message_matches_the_rule(tmp_path):
    """Before: an ID with a dash or underscore is allowed, but the message said "letters and digits only"."""
    page, tag = _signed_in(tmp_path, {"tak": {"host": "x", "channels": {"main": {}}}})
    flashes = asyncio.run(_post(page, tag, "/caltopo", {"url": "https://caltopo.com", "team_id": "AB 12!"}))
    assert any("dashes and underscores" in t for k, t in flashes if k == "bad")


def test_windows_downloads_nothing_unchecked():
    """Before: -Setup and -Install first upgraded pip itself, a download nothing checked, run with administrator
    rights, before the hash-checked install."""
    text = (ROOT / "deploy" / "windows" / "CaltopoBridge.ps1").read_text(encoding="utf-8")
    code = [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
    installs = [ln for ln in code if "-m pip" in ln]
    assert installs and all("--require-hashes" in ln and "requirements.lock" in ln for ln in installs)
