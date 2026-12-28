"""A review of the changes pushed to main from outside this project (7441cc5 to f14a7d0)."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_every_way_of_starting_the_windows_page_keeps_it_to_this_computer_unless_allowed():
    """Before: -Run started the setup page with no --listen, so it listened on the network (0.0.0.0) even when
    -Install had been told no other computer may open it."""
    text = (ROOT / "deploy" / "windows" / "CaltopoBridge.ps1").read_text(encoding="utf-8")
    starts = [ln for ln in text.splitlines()
              if ("caltopo_tak_setup serve" in ln or "'caltopo_tak_setup', 'serve'" in ln)
              and "Stop-Ours" not in ln and "-like" not in ln]
    assert len(starts) == 3, starts          # -Page, -Run and the startup task
    assert all("--listen" in ln and "Get-PageListen" in ln for ln in starts), starts


def test_the_readme_says_how_to_apply_settings_the_restart_button_doesnt():
    """The README said to press Restart after changing logging, backoff or status_file. The Status screen's Restart
    restarts the bridge inside the same program, which doesn't set up its log again or read status_file again."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "after changing one of those, press **Restart**" not in readme
    assert "docker compose restart bridge" in readme and "isn't enough for these" in readme


def test_a_flood_of_refused_sign_ins_doesnt_fill_the_log(tmp_path, monkeypatch, caplog):
    """Each sign-in try that was turned away, or came from a locked-out address, wrote a line to the page's log.
    A flood of tries wrote hundreds of thousands of lines a minute, so the log started new files again and again
    and the record of earlier sign-ins and wrong passwords was gone within seconds. Now the first is written in
    full and then one line a minute says how many more there were. Wrong passwords are still written one by one."""
    import asyncio
    import json
    import logging

    import yaml
    from aiohttp.test_utils import TestClient, TestServer

    from caltopo_tak_setup import auth
    from caltopo_tak_setup import web as w

    monkeypatch.setattr(auth, "WRONG_PASSWORD_PAUSE", 0)
    monkeypatch.setattr(w, "REFUSED_LOG_SECONDS", 0.3, raising=False)
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({"tak": {"host": "x", "channels": {"main": {}}}}), encoding="utf-8")
    (tmp_path / "setup-page.json").write_text(json.dumps({"password_hash": auth.hash_password("correct horse 1")}))
    page = w.Page(tmp_path / "config.yaml", proxies="127.0.0.1/32,::1/128")
    caplog.set_level(logging.INFO)

    def lines(text):
        return [r.getMessage() for r in caplog.records if text in r.getMessage()]

    async def go():
        async with TestClient(TestServer(w.make_app(page))) as c:
            origin = {"Origin": f"http://{c.server.host}:{c.server.port}"}

            async def attempt(pw, addr):
                r = await c.post("/login", data={"pw": pw}, allow_redirects=False,
                                 headers={**origin, "X-Forwarded-For": addr})
                return r.status
            for _ in range(auth.FAILS_ALLOWED):
                await attempt("guess", "203.0.113.9")
            assert len(lines("wrong page password from 203.0.113.9")) == auth.FAILS_ALLOWED
            for _ in range(200):
                await attempt("guess", "203.0.113.9")
            assert len(lines("sign-in refused: ")) == 1
            await asyncio.sleep(0.5)
            assert lines("199 more tries in the last") and "locked out" in lines("199 more tries")[0]

            page.sign_ins_waiting = auth.MAX_WAITING_SIGN_INS
            for i in range(100):
                await attempt("guess", f"198.51.100.{i}")
            page.sign_ins_waiting = 0
            assert len(lines("sign-in turned away from")) == 1
            await asyncio.sleep(0.5)
            assert lines("99 more tries in the last")

            # Someone who knows the password still gets in, and it's recorded.
            assert await attempt("correct horse 1", "192.0.2.7") == 302
            assert lines("signed in from 192.0.2.7")
    asyncio.run(go())
