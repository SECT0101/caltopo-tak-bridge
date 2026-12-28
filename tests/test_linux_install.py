"""The Linux install script (deploy/linux/caltopo-bridge.sh): running the bridge and its setup page on a Linux
computer without Docker, as systemd services, the way CaltopoBridge.ps1 does on Windows.

Installing needs root and systemd, so these tests check what can be checked without them: that the script
parses, what it prints, that the Python inside it runs on every Python the bridge supports (3.11 refused a
backslash inside an f-string's braces), and that the services it writes are locked down."""
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from caltopo_tak_setup import web as w
from .test_thirty_first_review import _get, _page

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "deploy" / "linux" / "caltopo-bridge.sh"
TEXT = SCRIPT.read_text(encoding="utf-8")

needs_sh = pytest.mark.skipif(shutil.which("sh") is None or sys.platform == "win32", reason="needs a Unix shell")


@needs_sh
@pytest.mark.parametrize("shell", ["sh", "dash", "bash"])
def test_the_script_parses(shell):
    if shutil.which(shell) is None:
        pytest.skip(f"no {shell} here")
    r = subprocess.run([shell, "-n", str(SCRIPT)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_the_script_is_plain_ascii_with_unix_line_endings():
    raw = SCRIPT.read_bytes()
    assert b"\r" not in raw and raw.isascii()
    assert raw.startswith(b"#!/bin/sh\n")


@needs_sh
def test_with_no_command_it_lists_the_commands():
    r = subprocess.run(["sh", str(SCRIPT)], capture_output=True, text=True)
    assert r.returncode == 2
    for c in ("install", "status", "restart", "uninstall"):
        assert f"sudo sh deploy/linux/caltopo-bridge.sh {c}" in r.stdout
    assert "set -eu" not in r.stdout and "#" not in r.stdout


@needs_sh
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="runs as root here")
@pytest.mark.parametrize("cmd", ["install", "status", "restart", "uninstall"])
def test_it_asks_for_sudo_and_changes_nothing_without_it(cmd):
    r = subprocess.run(["sh", str(SCRIPT), cmd], capture_output=True, text=True)
    assert r.returncode == 1 and "Run it with sudo" in r.stderr


def test_every_python_snippet_runs_on_this_python():
    snippets = re.findall(r"-I -c '([^']*)'", TEXT)
    assert len(snippets) >= 8
    for code in snippets:
        compile(code, "<caltopo-bridge.sh>", "exec")


def _status_snippet() -> str:
    m = re.search(r"as_bridge \"\$PY\" -I -c '\n(import json, sys, time\n.*?)\n' \"\$DATA/status.json\"", TEXT, re.S)
    assert m
    return m.group(1)


def _status(tmp_path, data) -> str:
    f = tmp_path / "status.json"
    f.write_text(json.dumps(data), encoding="utf-8")
    r = subprocess.run([sys.executable, "-I", "-c", _status_snippet(), str(f)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_status_says_what_the_windows_status_says(tmp_path):
    now = time.time()
    running = {"time": now, "paused": False, "tak": {"main": {"connected": True}, "tracks": {"connected": False}},
               "maps": [{"title": "Search", "id": "MAP01", "state": "ok", "error": ""},
                        {"title": "Training", "id": "MAP02", "state": "retrying", "error": "no answer from CalTopo"}]}
    assert _status(tmp_path, running).splitlines() == [
        "Bridge: running", "  TAK main: connected", "  TAK tracks: not connected",
        "  Map Search (MAP01): ok", "  Map Training (MAP02): retrying no answer from CalTopo"]
    assert _status(tmp_path, {"time": now - 300}).startswith("Bridge: not running (last report 300 seconds ago)")
    assert _status(tmp_path, {"time": now, "waiting": "tak.host is empty"}) == \
        "Bridge: waiting for its settings: tak.host is empty\n"
    assert _status(tmp_path, {"time": now, "paused": True, "paused_why": "stopped from the setup page"}) == \
        "Bridge: stopped from the setup page (press Start there, or run restart)\n"
    assert _status(tmp_path, {"time": now, "paused": True, "paused_why": "CalTopo refused it."}) == \
        "Bridge: stopped. CalTopo refused it. Or run restart.\n"
    missing = subprocess.run([sys.executable, "-I", "-c", _status_snippet(), str(tmp_path / "none.json")],
                             capture_output=True, text=True)
    assert missing.returncode == 0 and missing.stdout == ""


def _run_function_snippet(name: str, arg: Path) -> subprocess.CompletedProcess:
    m = re.search(name + r"\(\) \{.*?-I -c '\n(.*?)' \"\$DATA/setup-page.json\"", TEXT, re.S)
    assert m, name
    return subprocess.run([sys.executable, "-I", "-c", m.group(1), str(arg)], capture_output=True, text=True)


def test_it_knows_whether_the_page_has_a_password_and_where_it_listens(tmp_path):
    f = tmp_path / "setup-page.json"
    assert _run_function_snippet("has_password", f).returncode == 1          # no file yet
    f.write_text("not json", encoding="utf-8")
    assert _run_function_snippet("has_password", f).returncode == 1
    f.write_text(json.dumps({"password_hash": "scrypt$1$2$3", "listen": "127.0.0.1"}), encoding="utf-8")
    assert _run_function_snippet("has_password", f).returncode == 0
    assert _run_function_snippet("saved_listen", f).stdout.strip() == "127.0.0.1"
    f.write_text(json.dumps({"password_hash": ""}), encoding="utf-8")
    assert _run_function_snippet("has_password", f).returncode == 1
    assert _run_function_snippet("saved_listen", f).stdout.strip() == ""


def test_the_services_are_locked_down_and_run_as_the_bridges_own_account():
    unit = TEXT[TEXT.index("write_unit() {"):TEXT.index("do_install() {")]
    for line in ("User=$ACCOUNT", "Group=$ACCOUNT", "NoNewPrivileges=yes", "CapabilityBoundingSet=\n",
                 "ProtectSystem=strict", "ReadWritePaths=$DATA", "ProtectHome=yes", "PrivateTmp=yes",
                 "UMask=0077", "Restart=always", "WantedBy=multi-user.target"):
        assert line in unit, line
    assert 'write_unit "$BRIDGE_UNIT" "CalTopo TAK Bridge" "$PY -I -m caltopo_tak_bridge run -c $CONFIG"' in TEXT
    assert "caltopo_tak_setup serve -c $CONFIG --port $PORT --listen $listen" in TEXT
    # This computer only, unless the person installing said other computers may open the page.
    assert "listen=127.0.0.1\n" in TEXT
    assert re.search(r'if \[ "\$other" = yes \] && \[ "\$\(saved_listen\)" != "127.0.0.1" \]; then listen=0.0.0.0; fi',
                     TEXT)
    # The settings folder is the bridge account's alone, and the code only root can change.
    assert 'chown "$ACCOUNT:$ACCOUNT" "$DATA"\n    chmod 700 "$DATA"' in TEXT
    assert "chown -R root:root \"$APP\"\n    chmod -R u=rwX,go=rX \"$APP\"" in TEXT
    # Libraries: exact versions, checked against their hashes, ready-built only, and pip's own settings ignored.
    assert "--require-hashes --no-deps" in TEXT and "--only-binary=:all: -r \"$APP/requirements.lock\"" in TEXT
    assert "PIP_CONFIG_FILE=/dev/null" in TEXT


def test_root_reads_nothing_in_the_settings_folder_with_its_own_rights():
    """The settings folder belongs to the bridge's account. Root reading a file there could be pointed, by a
    link put there, at a file only root may read, so the script reads them as the bridge's account."""
    for fn in ("has_password", "saved_listen"):
        body = TEXT[TEXT.index(fn + "() {"):]
        assert body.split("\n", 2)[1].strip().startswith('as_bridge "$PY" -I -c'), fn
    assert 'fp=$(as_bridge "$PY" -I -c' in TEXT
    assert 'as_bridge "$PY" -I -c \'\nimport json, sys, time' in TEXT
    assert 'as_bridge tail -n 15 "$DATA/logs/bridge.log"' in TEXT
    assert 'as_bridge rm -f "$DATA/bridge.stopped"' in TEXT
    assert 'as_bridge "$PY" -I -m caltopo_tak_setup set-password -c "$CONFIG"' in TEXT
    assert 'runuser -u "$ACCOUNT" -- "$@"' in TEXT


def test_the_page_says_how_to_check_the_bridge_on_each_kind_of_computer(tmp_path, monkeypatch):
    page = _page(tmp_path)
    (tmp_path / "status.json").write_text(json.dumps({"time": time.time() - 600}), encoding="utf-8")
    monkeypatch.setattr(w.sys, "platform", "linux")
    monkeypatch.setattr(w, "_in_docker", lambda: False)
    text = asyncio.run(_get(page, "/status"))
    assert "sudo systemctl status caltopo-tak-bridge" in text and "docker compose" not in text
    monkeypatch.setattr(w, "_in_docker", lambda: True)
    text = asyncio.run(_get(page, "/status"))
    assert "docker compose ps" in text and "systemctl" not in text
