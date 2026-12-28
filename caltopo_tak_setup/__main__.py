"""python -m caltopo_tak_setup <command> -c config.yaml

  serve          run the setup page
  set-password   choose the page's password (typed in hidden)
  hash-password  print the hash of a password, for SETUP_PASSWORD_HASH (typed in hidden)

CaltopoBridge.ps1 -Page runs this for you on Windows.
"""
from __future__ import annotations

import argparse
import getpass
import logging
import os
import socket
import ssl
import sys
from pathlib import Path


def _can_bind(host: str) -> bool:
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as t:
            t.bind((host, 0))
        return True
    except OSError:
        return False


def _ask_password(auth) -> str:
    while True:
        pw = getpass.getpass("New password for the setup page (hidden, at least 10 characters): ")
        problem = auth.password_problem(pw, getpass.getpass("Type it again: "))
        if not problem:
            return pw
        print(problem, file=sys.stderr)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="caltopo_tak_setup", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["serve", "set-password", "hash-password"])
    ap.add_argument("-c", "--config", default="config.yaml", help="the bridge's settings file")
    ap.add_argument("--listen", default=None, help="0.0.0.0 = other computers too, 127.0.0.1 = this computer only")
    ap.add_argument("--port", type=int, default=None, help="[8766]")
    a = ap.parse_args(argv)
    if os.name != "nt":
        os.umask(0o077)       # files the page makes (settings, certificates, passwords) are its owner's only
    from . import auth
    if a.command == "hash-password":
        pw = _ask_password(auth)
        print(auth.hash_password(pw))
        return 0
    from .web import Page, SettingsUnreadable, make_app
    cfg_path = Path(a.config).resolve()
    if not cfg_path.exists():
        example = Path(__file__).resolve().parent.parent / "config.example.yaml"
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
        print(f"Made {cfg_path} from config.example.yaml")
    page = Page(cfg_path)
    if a.command == "set-password":
        try:
            page.settings()
        except SettingsUnreadable as e:
            print(e, file=sys.stderr)
            return 1
        if page.settings().get("password_hash", "") == os.environ.get("SETUP_PASSWORD_HASH", "").strip() != "":
            # The hash in .env wins over the file, so a password saved here would never work.
            print("SETUP_PASSWORD_HASH is set (in Docker's .env, or by an installer such as infra-TAK's module), and it "
                  "wins over a password chosen here. Change it there instead: make a new hash with "
                  "\"caltopo_tak_setup hash-password\", put it in .env, then run \"docker compose up -d\".")
            return 1
        pw = _ask_password(auth)
        changes = {"password_hash": auth.hash_password(pw)}
        if a.listen:
            changes["listen"] = a.listen
        if a.port:
            changes["port"] = a.port
        page.save_settings(**changes)
        print(f"Saved in {page.settings_file}")
        return 0

    from aiohttp import web

    from .certs import page_certificate
    # Sign-ins, wrong passwords and lock-outs are kept in logs/setup-page.log beside the settings, as well as printed.
    from caltopo_tak_bridge import LogFile, console_log_too
    handlers: list[logging.Handler] = []
    try:
        (page.folder / "logs").mkdir(parents=True, exist_ok=True)
        handlers.append(LogFile(page.folder / "logs" / "setup-page.log", maxBytes=1024 * 1024, backupCount=3,
                                encoding="utf-8"))
    except OSError as e:
        print(f"Can't keep the page's log file: {e}")
    if console_log_too(bool(handlers)):
        handlers.insert(0, logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", handlers=handlers)
    try:
        s = page.settings()
    except SettingsUnreadable as e:
        # The page still starts, so it can say so, but nobody can sign in until the file is put right.
        logging.getLogger("setup").error("%s", e)
        s = {}
    listen = a.listen or s.get("listen") or "0.0.0.0"
    port = a.port or int(s.get("port") or 8766)
    cert, key = page_certificate(page.folder)
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(str(cert), str(key))
    docker = Path("/.dockerenv").exists()
    if docker:
        print(f"Setup page on port {port}. Who can reach it is set by its port line in docker-compose.yml.")
    else:
        print(f"Setup page: https://localhost:{port}  (open to {'this computer only' if listen.startswith('127.') else 'other computers too'})")
    if not s.get("password_hash"):
        print("No page password yet. Choose one with: docker compose run --rm setup caltopo_tak_setup set-password -c "
              "/config/config.yaml" if docker else "No page password yet: open the address above on this computer to choose one.")
    if page.proxies:
        print("Behind a reverse proxy: X-Forwarded-For is believed from " + ", ".join(map(str, page.proxies)))
    hosts = [listen]
    six = "::" if listen == "0.0.0.0" else "::1" if listen == "127.0.0.1" else None
    if six and _can_bind(six):
        hosts.append(six)
    web.run_app(make_app(page), host=hosts, port=port, ssl_context=ctx, print=None, access_log=None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
