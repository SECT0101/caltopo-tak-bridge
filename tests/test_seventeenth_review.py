"""The seventeenth review: getting ready to go public. Security fixes for the Docker image's own system
files, and how to report a security problem."""
import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _module():
    spec = importlib.util.spec_from_file_location("caltopo_module", ROOT / "deploy" / "infra-tak" / "modules" / "caltopo.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_image_takes_in_debians_security_fixes():
    """Before: the image kept the system files (OpenSSL and others) the Python image was made with, some
    with known, fixed security holes."""
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"apt-get update --error-on=any\s*\\\s*&& apt-get upgrade -y", text)
    assert text.index("apt-get upgrade") < text.index("USER bridge")


def test_infra_tak_updates_rebuild_from_scratch(monkeypatch):
    """Before: the module's Update rebuilt from cached layers, so the system files never got newer."""
    mod = _module()
    actions = []
    ctx = {"_broker_compose": lambda d, a, timeout: actions.append(a) or 0,
           "load_settings": lambda: {}, "save_settings": lambda s: None}
    monkeypatch.setattr(mod, "SHA", "0" * 40)
    monkeypatch.setattr(mod, "_checkout_pin", lambda: None)
    monkeypatch.setattr(mod, "_latest_release", lambda fresh=False: {"tag": "v1.0.0", "version": "1.0.0", "commit": "0" * 40})
    monkeypatch.setattr(mod, "_checkout_release", lambda rel: None)
    monkeypatch.setattr(mod, "_write_env", lambda pw, secret: None)
    monkeypatch.setattr(mod, "_wait_healthy", lambda c: True)
    monkeypatch.setattr(mod, "_publish", lambda c, s: None)
    mod._run_update(ctx)
    assert actions == ["build --pull --no-cache", "up -d"] and mod._update["complete"]
    actions.clear()
    job = {}
    ctx["_docker_probe"] = lambda: (0, "27")
    mod.deploy(ctx, job, {})
    assert actions == ["build --pull --no-cache", "up -d"] and job["complete"]


def test_there_is_a_private_way_to_report_a_security_problem():
    text = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert "Report a vulnerability" in text and "public issue" in text
    assert "(SECURITY.md)" in (ROOT / "README.md").read_text(encoding="utf-8")
