"""The twenty-sixth review: the infra-TAK module could leave the setup page with a password nobody had."""
from .test_seventeenth_review import _module


def test_a_deploy_that_fails_partway_still_saves_the_page_password(monkeypatch):
    """Before: the password was saved only once the containers reported healthy. If they had started with it but
    didn't report healthy in time, the console showed no password, the page couldn't be opened, and a later
    Update made yet another password and didn't save that one either."""
    mod = _module()
    settings, written = {}, []
    ctx = {"_broker_compose": lambda d, a, timeout: 0, "_docker_probe": lambda: (0, "27"),
           "load_settings": lambda: dict(settings), "save_settings": lambda s: (settings.clear(), settings.update(s))}
    monkeypatch.setattr(mod, "SHA", "0" * 40)
    monkeypatch.setattr(mod, "_checkout_pin", lambda: None)
    monkeypatch.setattr(mod, "_write_env", lambda pw, secret: written.append(pw))
    monkeypatch.setattr(mod, "_wait_healthy", lambda c: False)          # too slow to report healthy
    job = {}
    mod.deploy(ctx, job, {})
    assert job["error"]
    assert written and settings.get(mod.S_PAGE_PW) == written[-1]        # the console has the password in use

    mod._run_update(ctx)                                                  # and an Update keeps using it
    assert written[-1] == written[0] == settings[mod.S_PAGE_PW]
