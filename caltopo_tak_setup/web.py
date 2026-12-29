"""The setup page: sign in, CalTopo account, maps and filters, TAK server and certificates, status.

Everything the page changes is written to config.local.yaml beside the settings file (passwords go
to secrets.json). The bridge notices within a few seconds and picks the changes up by itself.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import html
import ipaddress
import json
import logging
import os
import re
import secrets
import sys
import time
from pathlib import Path

import yaml
from aiohttp import web
from aiohttp.http_exceptions import HttpProcessingError

from caltopo_tak_bridge import __version__, files
from caltopo_tak_bridge.caltopo import CalTopoClient, CalTopoError
from caltopo_tak_bridge.cot import NAME_CONTROL
from caltopo_tak_bridge.config import (ACCOUNT_ID, DIRECTIONS, MAP_DEFAULTS, SHOW_KEYS, TEAM_COLORS, TRACK_DISPLAYS,
                                       ConfigError, host_problem, load_config, local_path, map_settings, read_yaml)
from caltopo_tak_bridge.positions import clean
from caltopo_tak_bridge.secrets import SecretStore, SecretsUnreadable

from . import auth, certs, iconpack
from .iconpack import IconPackError

STATIC = Path(__file__).with_name("static")
SHOW_WORDS = {"markers": "Markers", "lines": "Lines", "areas": "Areas", "assignments": "Assignments", "clues": "Clues",
              "live_tracks": "Live tracks", "finished_tracks": "Finished tracks"}
DIRECTION_WORDS = {"both": "Both ways", "receive": "CalTopo to TAK only", "send": "TAK to CalTopo only"}
DISPLAY_WORDS = {"position": "Position only", "trail": "Position and a short trail", "full": "Position and the whole track"}
STATE_WORDS = {"ok": "Working", "starting": "Starting", "retrying": "Retrying", "unreachable": "Can't reach CalTopo",
               "refused": "Refused by CalTopo", "error": "Problem", "send only": "Send only", "off": "Off", "paused": "Paused after many failures"}
COOKIE = "caltopo_setup"
MAP_ID = re.compile(r"[A-Za-z0-9]{1,40}")
BRIDGE_TASK = "CalTopo TAK Bridge"

PAGE = web.AppKey("page", object)
SESSIONS = web.AppKey("sessions", auth.Sessions)
MAX_BODY_SIGNED_OUT = 64 * 1024     # a sign-in form is tiny; nobody signed out gets to send megabytes
REFUSED_LOG_SECONDS = 60            # sign-in tries refused unchecked: one line with a count this often, not one each
# Behind infra-TAK, Authentik is the sign-in. Caddy adds this header, holding a secret, only after Authentik let the
# visitor through, next to the X-Authentik-Username header it copies from Authentik's answer.
PROXY_AUTH_HEADER = "X-Caltopo-Proxy-Auth"
PROXY_USER_HEADER = "X-Authentik-Username"
PROXY_AUTH_SHA256 = re.compile(r"[0-9a-f]{64}")

log = logging.getLogger("setup-page")


def h(v) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def trusted_proxies(text: str) -> list:
    """Address blocks of reverse proxies (such as Caddy on infra-TAK) whose X-Forwarded-For header is believed."""
    out = []
    for part in (text or "").replace(";", ",").split(","):
        part = part.strip()
        if part:
            try:
                out.append(ipaddress.ip_network(part, strict=False))
            except ValueError:
                log.error("SETUP_TRUSTED_PROXIES: %r isn't an address or address block; left out", part)
    return out


def _in_docker() -> bool:
    """Whether the page runs in a Docker container (Docker puts this file in every container)."""
    return Path("/.dockerenv").exists()


def _schtasks() -> str:
    """Windows' own schtasks.exe, by its full path: found by name, one put first in the page's search path (by any
    program running as Local Service, through that account's settings) would run as the page."""
    import ctypes
    buf = ctypes.create_unicode_buffer(260)
    n = ctypes.windll.kernel32.GetSystemDirectoryW(buf, 260)
    return os.path.join(buf.value if 0 < n < 260 else r"C:\Windows\System32", "schtasks.exe")


class SettingsUnreadable(Exception):
    """The page's own settings file (its password) is there but can't be read."""


def proxy_auth_digest(text: str, proxies: list) -> str:
    """SETUP_PROXY_AUTH_SHA256: the SHA-256 (64 hex characters) of the secret a web proxy in front of the page adds
    once its own sign-in (Authentik, on infra-TAK) let the visitor through. Only the digest is kept here, so the
    settings file doesn't hold the secret itself. Empty: the page asks for its own password, as it always has."""
    text = (text or "").strip().lower()
    if not text:
        return ""
    if not PROXY_AUTH_SHA256.fullmatch(text):
        log.error("SETUP_PROXY_AUTH_SHA256 isn't 64 hex characters, so the proxy's sign-in isn't accepted; "
                  "the page asks for its own password")
        return ""
    if not proxies:
        log.error("SETUP_PROXY_AUTH_SHA256 is set but SETUP_TRUSTED_PROXIES isn't, so the proxy's sign-in isn't "
                  "accepted; the page asks for its own password")
        return ""
    return text


class Page:
    def __init__(self, config_path: Path, proxies: str | None = None):
        self.config_path = Path(config_path).resolve()
        self.sign_in_turn = asyncio.Lock()     # one password check at a time (see auth.WRONG_PASSWORD_PAUSE)
        self.sign_ins_waiting = 0
        self.waiting_from: set[str] = set()     # addresses with a try waiting its turn
        self.refused: dict[str, dict] = {}      # sign-in tries refused unchecked, by why (see log_refused)
        self.proxies = trusted_proxies(os.environ.get("SETUP_TRUSTED_PROXIES", "") if proxies is None else proxies)
        self.proxy_auth = proxy_auth_digest(os.environ.get("SETUP_PROXY_AUTH_SHA256", ""), self.proxies)
        self.folder = self.config_path.parent
        self.local_file = local_path(self.config_path)
        self.settings_file = self.folder / "setup-page.json"
        self.store = SecretStore(self.folder)
        self.flashes: dict[str, list[tuple[str, str]]] = {}
        self.map_list: tuple[float, list[dict], str] = (0.0, [], "")
        self.last_call: dict[str, float] = {}

    def log_refused(self, why: str, text: str, *args) -> None:
        """Log a sign-in try refused without its password being checked (too many waiting, or a locked-out
        address). Those cost nothing to send, so thousands can come in a second, and a line for each would push
        everything else out of the log. The first is logged in full, then one line a minute says how many more
        there were. Wrong passwords are still logged one by one ("wrong page password from", for fail2ban)."""
        st = self.refused.setdefault(why, {"n": 0, "timer": None})
        if st["timer"] is None:
            log.warning(text, *args)
            st["timer"] = asyncio.get_running_loop().call_later(REFUSED_LOG_SECONDS, self._log_refused_count, why)
        else:
            st["n"] += 1

    def _log_refused_count(self, why: str) -> None:
        st = self.refused[why]
        st["timer"] = None
        if st["n"]:
            log.warning("sign-in: %d more tries in the last %d seconds were %s", st["n"], REFUSED_LOG_SECONDS, why)
            st["n"] = 0
            # Still coming: keep counting, rather than logging the next one in full.
            st["timer"] = asyncio.get_running_loop().call_later(REFUSED_LOG_SECONDS, self._log_refused_count, why)

    def too_soon(self, what: str, seconds: float = 10) -> bool:
        """True when a button that reaches CalTopo or TAK Server was pressed again within a few seconds.
        Pressing it over and over mustn't turn into a stream of connections (a server may ban the address)."""
        now = time.monotonic()
        if now - self.last_call.get(what, -1e9) < seconds:
            return True
        self.last_call[what] = now
        return False

    def _file_settings(self) -> dict:
        try:
            data = json.loads(self.settings_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except OSError as e:
            # Not taken as "no password yet" while it can't be opened (a virus scanner holding it, say): that
            # would let anyone at this computer choose a new one, and a save would write the file back without
            # the settings it held.
            raise SettingsUnreadable(f"{self.settings_file} can't be read ({e.strerror or e}). Nobody can sign in "
                                     "to the setup page until it can.") from e
        except ValueError as e:
            # Damaged: as good as missing (whoever could damage it could delete it), so a new password can be
            # chosen on this computer.
            log.error("%s is damaged (%s). Choose the page password again to make it afresh.", self.settings_file, e)
            return {}
        return data if isinstance(data, dict) else {}

    def settings(self) -> dict:
        """The page's own settings. A password hash given as SETUP_PASSWORD_HASH (by an installer such as
        infra-TAK's module, through docker compose) wins over the one in the file."""
        env = os.environ.get("SETUP_PASSWORD_HASH", "").strip()
        given = env.startswith("scrypt$") and env.count("$") == 5
        try:
            s = self._file_settings()
            self.said_unreadable = ""
        except SettingsUnreadable as e:
            if not given:
                raise
            # The password comes from outside the file, so signing in still works without it. Said once, not
            # on every page a screen that refreshes itself loads.
            if str(e) != getattr(self, "said_unreadable", ""):
                log.error("%s", e)
                self.said_unreadable = str(e)
            s = {}
        if given:
            s["password_hash"] = env
        return s

    def save_settings(self, **changes) -> None:
        s = self._file_settings() | changes
        self.folder.mkdir(parents=True, exist_ok=True)
        # It holds the page password's hash: readable by its owner only (Windows: the folder's rights cover it).
        files.save(self.settings_file, json.dumps(s, indent=2), private=True)
        try:
            os.chmod(self.settings_file, 0o600)
        except OSError:
            pass

    def cfg(self) -> dict:
        return load_config(self.config_path, check=False)

    def local(self) -> dict:
        return read_yaml(self.local_file)

    def write_local(self, data: dict) -> None:
        header = ("# Settings saved from the setup page. They are laid over config.yaml when the bridge reads it.\n"
                  "# Delete this file to go back to config.yaml as it is.\n")
        files.save(self.local_file, header + yaml.safe_dump(data, sort_keys=False, allow_unicode=True))

    def update_local(self, section: str, values: dict) -> None:
        data = self.local()
        cur = data.get(section) if isinstance(data.get(section), dict) else {}
        cur.update(values)
        data[section] = cur
        self.write_local(data)

    def client(self, cfg: dict | None = None) -> CalTopoClient:
        cfg = cfg or self.cfg()
        cc = cfg["caltopo"]
        return CalTopoClient(cc["url"], cc["team_id"], self.store.get(cc["credential_id_env"]),
                             self.store.get(cc["credential_secret_env"]), timeout=float(cc["timeout_seconds"]),
                             verify_tls=bool(cc.get("verify_tls", True)))

    def flash(self, token: str, kind: str, text: str) -> None:
        if token not in self.flashes and len(self.flashes) >= 500:
            # Messages for sign-ins that never came back to read them: keep the newest only.
            for old in list(self.flashes)[:250]:
                self.flashes.pop(old, None)
        self.flashes.setdefault(token, []).append((kind, text))


# --- plumbing ------------------------------------------------------------------------------------

def page_of(request: web.Request) -> Page:
    return request.app[PAGE]


LOCAL_NAMES = ("localhost", "127.0.0.1", "::1")


def client_address(request: web.Request) -> str:
    """Who is asking. Behind a reverse proxy every visitor arrives from the proxy's address, so one person's
    wrong passwords would lock everyone out. When the proxy is trusted (SETUP_TRUSTED_PROXIES), the address
    it adds last to X-Forwarded-For is used instead: the one the proxy itself saw."""
    remote = request.remote or ""
    proxies = page_of(request).proxies
    if not proxies:
        return remote
    try:
        if not any(ipaddress.ip_address(remote.split("%")[0]) in n for n in proxies):
            return remote
    except ValueError:
        return remote
    hops = [x.strip() for x in ",".join(request.headers.getall("X-Forwarded-For", [])).split(",") if x.strip()]
    for hop in reversed(hops):
        try:
            ip = ipaddress.ip_address(hop.strip("[]").split("%")[0])
        except ValueError:
            return remote
        if not any(ip in n for n in proxies):
            return str(ip)
    return remote


def is_local(request: web.Request) -> bool:
    """Opened on this computer, as https://localhost. The address typed in the browser (Host) is checked
    too, so a web site that points its own name at this computer can't pass as local."""
    try:
        host = (request.url.host or "").strip("[]").lower()
    except ValueError:
        return False
    return (request.remote or "") in LOCAL_NAMES and host in LOCAL_NAMES


def proxy_user(request: web.Request) -> str:
    """The Authentik user name, when the request came through the trusted proxy with the proxy's secret, so the
    name was put there by the proxy after its own sign-in. Anything else ("" back) gets the page's password form.
    Without the secret, a name alone proves nothing: any program on the server could send one."""
    page = page_of(request)
    if not page.proxy_auth:
        return ""
    try:
        if not any(ipaddress.ip_address((request.remote or "").split("%")[0]) in n for n in page.proxies):
            return ""
    except ValueError:
        return ""
    sent = request.headers.get(PROXY_AUTH_HEADER, "")
    if not sent or not hmac.compare_digest(hashlib.sha256(sent.encode("utf-8", "replace")).hexdigest(), page.proxy_auth):
        return ""
    name = (request.headers.get(PROXY_USER_HEADER) or "").strip()
    return name if 0 < len(name) <= 150 and name.isprintable() else ""


def back(location: str) -> web.HTTPFound:
    return web.HTTPFound(location)


def layout(request: web.Request, title: str, body: str, nav: bool = True, refresh: int = 0) -> web.Response:
    page = page_of(request)
    here = request.path
    links = [("/status", "Status"), ("/caltopo", "CalTopo"), ("/maps", "Maps"), ("/to-caltopo", "To CalTopo"), ("/tak", "TAK"),
             ("/icons", "Icons"), ("/log", "Log")]
    menu = ""
    if nav:
        menu = "<nav>" + "".join(f'<a href="{u}" class="{"here" if here.startswith(u) else ""}">{t}</a>' for u, t in links)
        menu += f'<form method="post" action="/logout" class="inline">{csrf(request)}<button class="link">Sign out</button></form></nav>'
    flashes = "".join(f'<div class="flash {k}">{h(t)}</div>'
                      for k, t in page.flashes.pop(request.get("token") or "", []))
    site = h(page.cfg().get("site") or "") if nav else ""
    meta = f'<meta http-equiv="refresh" content="{refresh}">' if refresh else ""
    return web.Response(content_type="text/html", text=f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">{meta}<title>{h(title)} - CalTopo TAK Bridge</title>
<link rel="stylesheet" href="/static/page.css"></head><body>
<header><div class="brand">CalTopo TAK Bridge<small>{site}</small></div>{menu}</header>
<main><h1>{h(title)}</h1>{flashes}{body}</main><footer>Version {h(__version__)}</footer></body></html>""")


def csrf(request: web.Request) -> str:
    s = request.get("session") or {}
    return f'<input type="hidden" name="csrf" value="{h(s.get("csrf", ""))}">'


# The page has no scripts at all, so the browser is told to run none: even if a name from TAK or
# CalTopo ever slipped through unescaped, it couldn't run as a script here.
HEADERS = {"X-Frame-Options": "DENY",
           "Content-Security-Policy": ("default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; "
                                       "base-uri 'none'; frame-ancestors 'none'"),
           # same-origin, not no-referrer: with no-referrer a browser sends "Origin: null" even on the page's own
           # forms, and then a form posted from a sandboxed frame on another site couldn't be told apart.
           "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin"}


def _same_origin(request: web.Request) -> bool:
    """A form posted from another web site (cross-site request forgery) carries that site's Origin.

    "Origin: null" is refused: the page's own forms always send its real Origin, and null is what a
    sandboxed frame or a data: page on another site sends. No Origin at all is a program, not a browser."""
    origin = request.headers.get("Origin")
    if origin is not None and origin.strip().lower() == "null":
        return False
    if not origin:
        referer = request.headers.get("Referer") or ""
        return not referer or referer.split("/")[2:3] == [request.host]
    return origin.split("://", 1)[-1] == request.host


async def _read_form(request: web.Request):
    """The form that was sent. One that is broken or cut off is the sender's doing and needs no sign-in to send, so
    it gets a plain answer and nothing in the log: an error for each would push the sign-ins out of it."""
    try:
        return await request.post()
    except web.HTTPException:
        raise
    except Exception as e:
        if isinstance(e, OSError) and not isinstance(e, ConnectionError):
            raise               # this computer's own trouble, such as a full disk
        raise web.HTTPBadRequest(text="That form arrived broken. Go back, reload the page and try again.") from None


class BrokenRequests(logging.Filter):
    """Keeps requests that aren't proper HTTP out of the log (aiohttp writes an error with a traceback for each)."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not (record.exc_info and isinstance(record.exc_info[1], (HttpProcessingError, web.RequestPayloadError)))


BROKEN_REQUESTS = BrokenRequests()


@web.middleware
async def security(request: web.Request, handler):
    try:
        resp = await _guarded(request, handler)
    except web.HTTPException as e:
        e.headers.update(HEADERS)
        raise
    except OSError as e:
        # A full disk, or a file the page isn't allowed to change. Say so in words instead of a bare
        # "500 Internal Server Error".
        page = page_of(request)
        log.error("couldn't do %s %s: %s", request.method, request.path, e)
        what = ("The disk is full. Free some space on this computer, then <a href=\"/status\">go back</a> and try again."
                if files.disk_full(e) else
                "<a href=\"/status\">Go back</a> and try again. If it keeps happening, check that the setup page can "
                "still change the files in that folder.")
        resp = web.Response(status=500, content_type="text/html", text=f"""<!doctype html><html lang="en"><head>
<meta charset="utf-8"><title>Couldn't save - CalTopo TAK Bridge</title><link rel="stylesheet" href="/static/page.css">
</head><body><main><h1>That couldn't be saved</h1><div class="flash bad">{h(e.strerror or e)}</div>
<p>The setup page couldn't write to {h(page.folder)}. {what}</p></main></body></html>""")
    except ConfigError as e:
        # The settings file has a mistake typed into it. Say what and where instead of a bare error page.
        page = page_of(request)
        resp = web.Response(status=500, content_type="text/html", text=f"""<!doctype html><html lang="en"><head>
<meta charset="utf-8"><title>Settings problem - CalTopo TAK Bridge</title><link rel="stylesheet" href="/static/page.css">
</head><body><main><h1>The settings can't be read</h1><div class="flash bad">{h(e)}</div>
<p>Fix the mistake in {h(page.config_path)} or {h(page.local_file)} with a text editor, then reload this page.
The bridge keeps running with the settings it had.</p></main></body></html>""")
    resp.headers.update(HEADERS)
    return resp


async def _guarded(request: web.Request, handler):
    if request.method == "POST" and not _same_origin(request):
        raise web.HTTPForbidden(text="This form was sent from another web site, so it was refused. "
                                     "If you opened this page yourself, reload it and try again.")
    if request.path.startswith("/static/") or request.path == "/health":
        return await handler(request)
    page = page_of(request)
    sessions = request.app[SESSIONS]
    try:
        # Read once for the whole request: read again, a file that became unreadable in between gave a bare 500.
        request["page_settings"] = settings = page.settings()
        has_pw = bool(settings.get("password_hash"))
    except SettingsUnreadable as e:
        log.error("%s", e)
        return web.Response(status=503, text="The setup page's own settings file can't be read, so nobody can sign in. "
                                             "Its log, on the computer the bridge runs on, says why.")
    user = proxy_user(request)
    if user:
        return await _signed_in_at_proxy(request, handler, user, settings)
    if request.path in ("/login", "/first"):
        if request.method == "POST" and (request.content_length is None or request.content_length > MAX_BODY_SIGNED_OUT):
            raise web.HTTPRequestEntityTooLarge(MAX_BODY_SIGNED_OUT, request.content_length or 0)
        if not has_pw and request.path == "/login":
            raise back("/first")
        # Not kept by the browser: a copy from before an update could post the form the old way.
        resp = await handler(request)
        resp.headers["Cache-Control"] = "no-store"
        return resp
    if not has_pw:
        raise back("/first")
    token = request.cookies.get(COOKIE)
    s = sessions.get(token, auth.password_tag(settings.get("password_hash", "")))
    if not s:
        raise back("/login")
    request["session"], request["token"] = s, token
    if request.method == "POST":
        form = await _read_form(request)
        if not hmac.compare_digest(str(form.get("csrf") or ""), s["csrf"]):
            raise web.HTTPForbidden(text="This form is out of date. Go back, reload the page and try again.")
        request["form"] = form
    resp = await handler(request)
    resp.headers["Cache-Control"] = "no-store"
    return resp


async def _signed_in_at_proxy(request: web.Request, handler, user: str, settings: dict):
    """Signed in at the proxy (Authentik): no page password. The page still keeps a session of its own, for the
    forms' check against other web sites, tied to this user name."""
    sessions = request.app[SESSIONS]
    if request.path in ("/login", "/first"):
        raise back("/status")
    who = "authentik:" + user
    tag = auth.password_tag(settings.get("password_hash", ""))
    token = request.cookies.get(COOKIE)
    s = sessions.get(token, tag)
    started = ""
    if not s or s.get("who") != who:
        token = started = sessions.start(who, tag)
        s = sessions.get(token, tag)
        log.info("signed in through Authentik as %s from %s", user, client_address(request))
    request["session"], request["token"], request["proxy_user"] = s, token, user
    try:
        if request.method == "POST":
            form = await _read_form(request)
            if not hmac.compare_digest(str(form.get("csrf") or ""), s["csrf"]):
                raise web.HTTPForbidden(text="This form is out of date. Go back, reload the page and try again.")
            request["form"] = form
        resp = await handler(request)
    except web.HTTPException as e:
        if started:
            e.set_cookie(COOKIE, started, httponly=True, secure=True, samesite="Strict")
        raise
    if started:
        resp.set_cookie(COOKIE, started, httponly=True, secure=True, samesite="Strict")
    resp.headers["Cache-Control"] = "no-store"
    return resp


# --- signing in ---------------------------------------------------------------------------------

def _field(form, name: str) -> str:
    """A text box's value. A file sent in its place counts as empty, so a made-up form can't crash the page."""
    v = form.get(name, "")
    return v if isinstance(v, str) else ""


async def first(request: web.Request) -> web.Response:
    page = page_of(request)
    if request["page_settings"].get("password_hash"):
        raise back("/login")
    if not is_local(request):
        return layout(request, "Choose a password", '<div class="card narrow"><p>The page\'s password can only be chosen on '
                      "the computer the bridge runs on. Either open https://localhost:8766 there, or run this there:</p>"
                      "<p><b>Docker:</b> <code>docker compose run --rm setup caltopo_tak_setup set-password -c /config/config.yaml</code></p>"
                      "<p><b>Windows:</b> <code>CaltopoBridge.ps1 -Setup</code> from an Administrator PowerShell.</p>"
                      "<p><b>Linux:</b> <code>sudo sh deploy/linux/caltopo-bridge.sh install</code> from the bridge's folder.</p>"
                      "<p>Then reload this page.</p></div>", nav=False)
    err = ""
    if request.method == "POST":
        f = await _read_form(request)
        problem = auth.password_problem(_field(f, "pw"), _field(f, "again"))
        if not problem:
            page.save_settings(password_hash=auth.hash_password(_field(f, "pw")))
            log.info("the page password was chosen")
            raise back("/login")
        err = f'<div class="flash bad">{h(problem)}</div>'
    return layout(request, "Choose a password", f"""<form method="post" class="card narrow">{err}
<p>This password protects the setup page. Pick one with at least 10 characters.</p>
<label>Password<input type="password" name="pw" autocomplete="new-password" required></label>
<label>Type it again<input type="password" name="again" autocomplete="new-password" required></label>
<button>Save</button></form>""", nav=False)


async def _password_right(page: "Page", sessions: auth.Sessions, pw: str, stored: str, who: str) -> bool:
    """Check a password away from the page's own loop (scrypt takes tens of milliseconds and a lot of memory),
    one at a time for the whole page, with a pause after a wrong one. An address someone has signed in from
    before doesn't wait behind everyone else's tries: a flood of guesses can't keep the admin out. It still has
    its own lock-out, and its wrong passwords still hold up the others."""
    # Counted before any waiting, so many tries sent at once can't all pass the lock-out check first. A right
    # password clears it again when the session starts.
    sessions.failed(who)
    if who in sessions.known:
        right = await asyncio.to_thread(auth.check_password, pw, stored)
        if not right:
            async with page.sign_in_turn:
                await asyncio.sleep(sessions.pause())
        return right
    page.sign_ins_waiting += 1
    page.waiting_from.add(who)
    try:
        async with page.sign_in_turn:
            right = await asyncio.to_thread(auth.check_password, pw, stored)
            if not right:
                await asyncio.sleep(sessions.pause())
            return right
    finally:
        page.sign_ins_waiting -= 1
        page.waiting_from.discard(who)


async def login(request: web.Request) -> web.Response:
    page, sessions = page_of(request), request.app[SESSIONS]
    addr = client_address(request)
    who = auth.client_key(addr)
    err = ""
    if request.method == "POST":
        f = await _read_form(request)
        # Checked only once the form has arrived, with no waiting between this check and counting a wrong
        # password. Otherwise many tries sent at once all pass the check before the first one is counted.
        wait = sessions.locked(who)
        if wait:
            mins = -(-wait // 60)
            err = f"Too many tries. Wait {mins} minute{'s' if mins != 1 else ''}."
            page.log_refused("refused from addresses that were locked out",
                             "sign-in refused: %s is locked out for %d more minute(s)", who, mins)
        elif who not in sessions.known and (who in page.waiting_from or page.sign_ins_waiting >= auth.MAX_WAITING_SIGN_INS):
            # One waiting try per address, so one address can't fill the line.
            err = "Too many people are trying to sign in right now. Try again in a minute."
            page.log_refused("turned away because too many were waiting",
                             "sign-in turned away from %s: %d tries already waiting", addr, page.sign_ins_waiting)
        elif await _password_right(page, sessions, _field(f, "pw"), stored := request["page_settings"].get("password_hash", ""), who):
            log.info("signed in from %s", addr)
            resp = back("/status")
            # Starting the session also clears the try counted against this address.
            resp.set_cookie(COOKIE, sessions.start(who, auth.password_tag(stored)), httponly=True, secure=True,
                            samesite="Strict")
            raise resp
        else:
            err = "That password isn't right."
            log.warning("wrong page password from %s", addr)
            if sessions.locked(who):
                log.warning("%s is locked out for %d minutes after %d wrong passwords", who,
                            auth.LOCK_SECONDS // 60, auth.FAILS_ALLOWED)
    return layout(request, "Sign in", f"""<form method="post" class="card narrow">
{f'<div class="flash bad">{h(err)}</div>' if err else ''}
<label>Password<input type="password" name="pw" autocomplete="current-password" autofocus required></label>
<button>Sign in</button></form>""", nav=False)


async def logout(request: web.Request) -> web.Response:
    request.app[SESSIONS].end(request.get("token"))
    # Signed in through Authentik: sign out there, or the next page would sign straight back in.
    resp = back("/outpost.goauthentik.io/sign_out" if request.get("proxy_user") else "/login")
    resp.del_cookie(COOKIE)
    raise resp


# --- status -------------------------------------------------------------------------------------

def _ago(t: float) -> str:
    if not t:
        return "never"
    s = max(0, int(time.time() - t))
    return f"{s} seconds ago" if s < 120 else f"{s // 60} minutes ago" if s < 7200 else f"{s // 3600} hours ago"


async def status(request: web.Request) -> web.Response:
    cfg = page_of(request).cfg()
    path = Path(cfg.get("status_file") or "")
    try:
        st = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = None
    if st and time.time() - st.get("time", 0) <= 30 and st.get("waiting"):
        body = ('<div class="card"><p class="big bad">Waiting for its settings</p><p>The bridge is running, but '
                "these settings have to be finished before it can start. It starts by itself within a few seconds "
                f'once they are.</p><pre class="log">{h(st["waiting"])}</pre><p>Most are done on the '
                '<a href="/tak">TAK</a> screen: the server address, its certificate authority, and a connection with '
                "the bridge's certificate.</p></div>")
        return layout(request, "Status", body, refresh=10)
    if st and time.time() - st.get("time", 0) <= 30 and st.get("paused"):
        why = str(st.get("paused_why") or "")
        why = ("The bridge was stopped on this page." if not why or why.startswith("stopped from the setup page")
               else why)
        body = (f'<div class="card"><p class="big bad">Stopped</p><p>{h(why)}</p><p>Nothing is '
                "sent to TAK or CalTopo until you start it again. It stays stopped after the computer restarts.</p>"
                f'<form method="post" action="/bridge/start">{csrf(request)}<button>Start the bridge</button></form></div>')
        return layout(request, "Status", body, refresh=10)
    if not st or time.time() - st.get("time", 0) > 30:
        start = ""
        if sys.platform == "win32":
            start = (f'<form method="post" action="/bridge/start">{csrf(request)}<button>Start the bridge</button></form>'
                     '<p class="small">If this doesn\'t work, run CaltopoBridge.ps1 -Install once from an Administrator '
                     "PowerShell. After that the bridge runs in the background and starts with Windows.</p>")
        elif _in_docker():
            start = ("<p>Check that the bridge's container is running: <code>docker compose ps</code>, and "
                     "<code>docker compose logs bridge</code> for what it said last.</p>")
        else:
            start = ("<p>Check that the bridge is running: <code>sudo systemctl status caltopo-tak-bridge</code> shows "
                     "whether it is, and what it said last.</p>")
        if _disk_full(page_of(request).folder):
            body = ('<div class="card"><p class="big bad">The disk is full</p><p>The disk that holds the bridge\'s '
                    f"settings and logs ({h(page_of(request).folder)}) is full, so the bridge can't report in here, "
                    "and nothing can be saved. Free some space on this computer. This screen catches up by itself."
                    "</p></div>")
            return layout(request, "Status", body, refresh=10)
        body = ('<div class="card"><p class="big bad">The bridge isn\'t running</p>'
                f"<p>It hasn't reported in the last 30 seconds.</p>{start}</div>")
        return layout(request, "Status", body, refresh=10)
    tak = "".join(f'<li><span class="dot {"good" if c["connected"] else "bad"}"></span>{h(n)}: '
                  f'{"connected" if c["connected"] else "not connected"}, {c["sent"]} messages sent'
                  + (f'<br><span class="small">{h(c["error"])}</span>' if c.get("error") and not c["connected"] else "")
                  + "</li>" for n, c in st["tak"].items())
    rows = ""
    for m in st["maps"]:
        good = m["state"] in ("ok", "send only")
        counts = ", ".join(f"{SHOW_WORDS.get(k, k)}: {v}" for k, v in m["on_tak"].items()) or "Nothing"
        rows += (f'<tr><td><span class="dot {"good" if good else "bad"}"></span>{h(m["title"])} <span class="small">{h(m["id"])}</span></td>'
                 f'<td>{h(DIRECTION_WORDS.get(m["direction"], m["direction"]))}</td><td>{h(STATE_WORDS.get(m["state"], m["state"]))}'
                 f'{"<br><span class=small>" + h(m["error"]) + "</span>" if m["error"] else ""}</td>'
                 f'<td>{_ago(m["last_ok"])}</td><td>{h(counts)}</td></tr>')
    controls = (f'<div class="buttons"><form method="post" action="/bridge/restart" class="inline">{csrf(request)}'
                '<button>Restart</button></form> '
                f'<form method="post" action="/bridge/stop" class="inline">{csrf(request)}<button class="test">Stop</button></form></div>'
                '<p class="small">Restart reconnects to CalTopo and TAK, for example after a change on the TAK Server. '
                "Stop keeps the bridge stopped, even after the computer restarts, until you press Start.</p>")
    body = f"""<div class="card"><p class="big good">Running</p>{controls}{_cert_warnings(cfg)}
<p class="small">Started {_ago(st['started'])}. CalTopo: {h(st['caltopo']['url'])}
({'signed in with the saved credential' if st['caltopo']['signed'] else 'no credential: public maps only'}).</p>
<h2>TAK</h2><ul class="lights">{tak}</ul></div>
{_to_caltopo_status(st.get("to_caltopo"))}{_from_tak_status(st.get("from_tak"), st.get("caltopo") or {}, cfg)}
<div class="card"><h2>Maps</h2>{'<table><tr><th>Map</th><th>Direction</th><th>State</th><th>Last read</th><th>On TAK now</th></tr>' + rows + '</table>' if rows else '<p>No maps chosen yet. Pick some under <a href="/maps">Maps</a>.</p>'}</div>"""
    return layout(request, "Status", body, refresh=10)


def _disk_full(folder: Path) -> bool:
    import shutil
    try:
        return shutil.disk_usage(folder).free < 256 * 1024
    except OSError:
        return False


def _cert_warnings(cfg: dict) -> str:
    """A line for each certificate that has run out or runs out within 30 days. TAK Server refuses an expired
    one, and the only other sign would be a connection that keeps failing."""
    found = [("the TAK Server's certificate authority", cfg["tak"].get("ca_file") or "")]
    found += [(f"TAK connection {n}", ch.get("cert_file") or "") for n, ch in cfg["tak"]["channels"].items()]
    lines = []
    for what, path in found:
        d = certs.describe_file(path) if path else {"problem": "not set"}
        if "problem" in d:
            continue
        if d["days_left"] < 0:
            lines.append(f"The certificate for {h(what)} expired on {h(d['expires'])}. TAK Server refuses it.")
        elif d["days_left"] < 30:
            lines.append(f"The certificate for {h(what)} expires on {h(d['expires'])} ({d['days_left']} days).")
    if not lines:
        return ""
    return ('<ul class="lights">' + "".join(f'<li><span class="dot bad"></span>{x} Load a new one on the '
                                              '<a href="/tak">TAK</a> screen.</li>' for x in lines) + "</ul>")


def _to_caltopo_status(tc: dict | None) -> str:
    if not tc:
        return ""
    if not tc["enabled"]:
        return '<div class="card"><h2>TAK users to CalTopo</h2><p>Off. Turn it on under <a href="/to-caltopo">To CalTopo</a>.</p></div>'
    good = tc["state"] == "ok"
    n = sum(1 for u in tc["users"] if u["chosen"])
    err = f'<br><span class="small">{h(tc["error"])}</span>' if tc["error"] else ""
    return (f'<div class="card"><h2>TAK users to CalTopo</h2><p><span class="dot {"good" if good else "bad"}"></span>'
            f'{h(STATE_WORDS.get(tc["state"], tc["state"]))}: {n} TAK user{"s" if n != 1 else ""} being sent, '
            f'{tc["sent"]} positions sent, last {_ago(tc["last_ok"])}.{err}</p>'
            '<p class="small">Who is sent, and which maps show them: <a href="/to-caltopo">To CalTopo</a>.</p></div>')


def _flag(page: "Page", name: str) -> Path:
    return page.folder / name


def _bridge_alive(page: "Page") -> bool:
    try:
        st = json.loads(Path(page.cfg().get("status_file") or "").read_text(encoding="utf-8"))
        return time.time() - st.get("time", 0) <= 30
    except (OSError, ValueError):
        return False


async def bridge_stop(request: web.Request) -> web.Response:
    page = page_of(request)
    _flag(page, "bridge.stopped").write_text("stopped from the setup page\n", encoding="utf-8")
    page.flash(request["token"], "good", "Stopping the bridge. This screen shows it stopped within a few seconds.")
    raise back("/status")


async def bridge_restart(request: web.Request) -> web.Response:
    page = page_of(request)
    _flag(page, "bridge.restart").write_text("restart\n", encoding="utf-8")
    page.flash(request["token"], "good", "Restarting the bridge. It reconnects to CalTopo and TAK within a few seconds.")
    raise back("/status")


def _from_tak_status(ft: dict | None, ct: dict, cfg: dict) -> str:
    if not ft:
        return ""
    s, errs = ft["stats"], ft.get("errors") or {}
    wanted = any(ms["direction"] in ("both", "send") and ms.get("send_tak_items")
                 for ms in (map_settings(cfg, m) for m in cfg["maps"]))
    if not any(s.values()) and not errs and not wanted:
        return ('<div class="card"><h2>TAK items to CalTopo</h2><p>Off. To send what TAK users draw to a map, '
                'open the map on the <a href="/maps">Maps</a> screen.</p></div>')
    if not any(s.values()) and not errs:
        why = "" if ct.get("signed") else " Your CalTopo account isn't connected yet (CalTopo screen)."
        return f'<div class="card"><h2>TAK items to CalTopo</h2><p>Nothing sent yet.{why}</p></div>'
    lines = "".join(f'<li><span class="dot bad"></span>Map {h(mid)}: {h(e)}</li>' for mid, e in errs.items())
    return (f'<div class="card"><h2>TAK items to CalTopo</h2><p>{s["added"]} added, {s["updated"]} changed, '
            f'{s["deleted"]} deleted, {s["failed"]} failed.</p>{"<ul class=lights>" + lines + "</ul>" if lines else ""}</div>')


async def bridge_start(request: web.Request) -> web.Response:
    """Clear a Stop, and on Windows start the startup task (made by CaltopoBridge.ps1 -Install) if the bridge isn't running."""
    page = page_of(request)
    _flag(page, "bridge.stopped").unlink(missing_ok=True)
    if _bridge_alive(page) or sys.platform != "win32":
        page.flash(request["token"], "good", "Starting the bridge. This screen turns green within a few seconds.")
        raise back("/status")
    try:
        proc = await asyncio.create_subprocess_exec(_schtasks(), "/Run", "/TN", BRIDGE_TASK,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), 30)
        except asyncio.TimeoutError:
            proc.kill()
            raise
        if proc.returncode == 0:
            page.flash(request["token"], "good", "Starting the bridge. This screen turns green within about 15 seconds.")
        else:
            page.flash(request["token"], "bad", "Windows couldn't start the bridge task: "
                       + out.decode(errors="replace").strip() + " Run CaltopoBridge.ps1 -Install once to set it up.")
    except (OSError, asyncio.TimeoutError) as e:
        page.flash(request["token"], "bad", f"Couldn't start the bridge: {e}")
    raise back("/status")


def _tail(path: Path, lines: int = 200, most: int = 256 * 1024) -> list[str]:
    """The last lines of a log file, reading only its end: a log can be large, and the screen reloads itself."""
    with path.open("rb") as fh:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        fh.seek(max(0, size - most))
        data = fh.read(most)
    # Split at line ends only: splitlines() also splits at Unicode line breaks, which a TAK callsign could hold
    # to show a made-up log line.
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n").split("\n")
    if text and text[-1] == "":
        text.pop()
    if size > most and text:
        text = text[1:]          # the first line was probably cut in half
    return text[-lines:]


async def log_page(request: web.Request) -> web.Response:
    cfg = page_of(request).cfg()
    p = cfg["logging"].get("file") or ""
    try:
        lines = _tail(Path(p)) if p else []
    except OSError:
        lines = []
    text = "\n".join(lines) or "No log yet." if p else "Logging to a file is turned off (logging: file: in config.yaml)."
    return layout(request, "Log", f'<div class="card"><p class="small">{h(p)}</p><pre class="log">{h(text)}</pre></div>', refresh=15)


# --- CalTopo account ----------------------------------------------------------------------------

async def caltopo_page(request: web.Request) -> web.Response:
    page = page_of(request)
    cfg = page.cfg()
    cc = cfg["caltopo"]
    saved = page.store.names()

    def has(env):
        if env in saved:
            return '<span class="ok">saved</span>'
        if os.environ.get(env):
            # Given to the page as a setting of its own (Docker's environment): Forget can't remove it.
            return '<span class="ok">set outside this page</span>'
        return '<span class="missing">not saved</span>'
    body = f"""<div class="flash info"><b>No Team account or sign-in is needed to bring CalTopo into TAK.</b> Leave these
empty, press Save, and continue on the <a href="/maps">Maps</a> screen: add each map by its ID. This works for any map
shared so that anyone with the link can view it. To send items drawn in TAK to CalTopo, connect your own CalTopo
account further down this screen.</div>
<form method="post" action="/caltopo" class="card">{csrf(request)}
<h2>Account</h2>
<label>CalTopo address<input name="url" value="{h(cc['url'])}" required>
<span class="hint">https://caltopo.com, https://sartopo.com, or a CalTopo Desktop computer such as http://192.168.1.20:8080</span></label>
<label>Account or Team ID<input name="team_id" value="{h(cc['team_id'])}">
<span class="hint">Filled in for you when you connect your own account below. For a Team: Team Admin page, Details tab.
Needed for the list of your maps.</span></label>
<h2>Service account</h2>
<p class="small">A team admin makes a service account on the Team Admin page (Details tab). Give it read access to only
read maps, or write access if the bridge will also send to CalTopo. CalTopo shows the secret only once.</p>
<div class="row"><label>Credential ID ({has(cc['credential_id_env'])})<input name="cred_id" autocomplete="off"
placeholder="leave empty to keep what's saved"></label>
<label>Secret ({has(cc['credential_secret_env'])})<input type="password" name="cred_secret" autocomplete="new-password"
placeholder="leave empty to keep what's saved"></label></div>
<h2>Updates</h2>
<label>Check each map every (seconds)<input type="number" name="update_seconds" min="2" max="3600" value="{h(cc['update_seconds'])}">
<span class="hint">5 makes live tracks show up quicker. A live track can't move faster than its phone or tracker reports to CalTopo.</span></label>
<button>Save</button></form>
<form method="post" action="/caltopo/connect" class="card">{csrf(request)}
<h2>Connect your own CalTopo account</h2>
<p>This lets the bridge add the markers, lines and areas drawn in TAK to maps you can edit, and lists your maps.
It works with a free or paid account and needs no Team account. CalTopo doesn't document this way of connecting,
so it could change. The bridge acts as you on maps you can edit, and CalTopo has no undo.</p>
<ol>
<li>Make sure you are signed in to CalTopo in this browser.</li>
<li>Open <a href="https://caltopo.com/app/activate/offline?redirect=localhost" target="_blank" rel="noopener">CalTopo's
device sign-in page</a> (it opens in a new tab).</li>
<li>Check it names your CalTopo account. Where it says "Your device will be synced as", type <b>TAK bridge</b>.
Tick <b>localhost is my offline instance</b> and press <b>Sync Account</b>.</li>
<li>Your browser then shows an error page saying it can't reach localhost. That is expected. Copy the whole address
from the address bar of that page and paste it here.</li></ol>
<label>Address of the error page<input name="activation" autocomplete="off" placeholder="http://localhost/...code=..."></label>
<button>Connect</button>
<p class="small">The bridge saves the credential with the other passwords. You'll see it as "TAK bridge" under
Your Account, Credentials, on caltopo.com, where you can delete it to cut the bridge off.</p></form>
<form method="post" action="/caltopo/forget" class="card">{csrf(request)}<h2>Disconnect</h2>
<p class="small">Deletes the saved credential from this computer. The bridge then reads maps without signing in and stops
sending TAK items to CalTopo. To cut the credential off for good, also delete it under Your Account, Credentials, on caltopo.com.</p>
<button class="test">Forget the saved CalTopo credential</button></form>
<form method="post" action="/caltopo/test" class="card">{csrf(request)}<h2>Test</h2>
<p class="small">Signs in to CalTopo with the saved settings and reads your list of maps. Nothing is changed.</p>
<button class="test">Test the CalTopo sign-in</button></form>"""
    return layout(request, "CalTopo", body)


async def caltopo_save(request: web.Request) -> web.Response:
    page, f = page_of(request), request["form"]
    cfg = page.cfg()
    try:
        secs = max(2, min(3600, int(_field(f, "update_seconds") or 10)))
    except ValueError:
        secs = 10
    url = _field(f, "url").strip().rstrip("/")
    if not re.fullmatch(r"https?://[A-Za-z0-9.\-]+(:\d{1,5})?", url):
        page.flash(request["token"], "bad", "The CalTopo address should look like https://caltopo.com or http://192.168.1.20:8080.")
        raise back("/caltopo")
    team = _field(f, "team_id").strip()
    if team and not ACCOUNT_ID.fullmatch(team):         # the same rule as the settings file and Connect use
        page.flash(request["token"], "bad", "The account or Team ID is letters, digits, dashes and underscores only.")
        raise back("/caltopo")
    secret = "".join(_field(f, "cred_secret").split())
    if secret:
        try:
            base64.b64decode(secret, validate=True)
        except (binascii.Error, ValueError):
            page.flash(request["token"], "bad", "That secret isn't complete, or has extra characters in it. Copy it "
                                                 "again, whole, from CalTopo.")
            raise back("/caltopo")
    cc = cfg["caltopo"]
    started = _save_credential(page, request, {cc["credential_id_env"]: _field(f, "cred_id").strip(),
                                               cc["credential_secret_env"]: secret},
                               {"url": url, "team_id": team, "update_seconds": secs})
    page.map_list = (0.0, [], "")
    page.flash(request["token"], "good", "Saved. The bridge picks the change up within a few seconds."
               + (" It had stopped because CalTopo refused the old credential: it is started again." if started else ""))
    raise back("/caltopo")


def _save_credential(page: "Page", request: web.Request, values: dict, settings: dict) -> bool:
    """Save a CalTopo credential and the settings that go with it, both or neither: the bridge never gets a
    credential with another account's ID. True when the bridge had stopped itself because CalTopo refused the
    old credential, and is started again."""
    old = {k: page.store.get(k, environ={}) for k in values if values[k]}
    try:
        page.store.set(values)
    except SecretsUnreadable as e:
        page.flash(request["token"], "bad", str(e))
        raise back("/caltopo")
    try:
        page.update_local("caltopo", settings)
    except OSError as e:
        try:
            page.store.set({k: v for k, v in old.items() if v})
            page.store.forget([k for k, v in old.items() if not v])
        except (OSError, SecretsUnreadable) as e2:
            log.error("the new CalTopo credential couldn't be taken back after the settings failed to save: %s", e2)
        page.flash(request["token"], "bad", f"The settings couldn't be saved ({e.strerror or e}), so nothing was changed. "
                                             + ("The disk is full: free some space, then try again." if files.disk_full(e)
                                                else "Try again."))
        raise back("/caltopo")
    # Stopped by the bridge itself because CalTopo refused the credential: a new one is the fix, so start again.
    flag = _flag(page, "bridge.stopped")
    try:
        if flag.read_text(encoding="utf-8", errors="replace").startswith("CalTopo refused the saved credential"):
            flag.unlink(missing_ok=True)
            return True
    except OSError:
        pass
    return False


async def caltopo_connect(request: web.Request) -> web.Response:
    """Finish CalTopo's device sign-in: swap the one-time code for this account's credential."""
    page, f = page_of(request), request["form"]
    cfg = page.cfg()
    text = (_field(f, "activation") or "").strip()
    if page.too_soon("caltopo-connect", 5):
        page.flash(request["token"], "bad", "Wait a few seconds, then press Connect again.")
        raise back("/caltopo")
    m = re.search(r"code=([A-Za-z0-9]+)", text) or re.fullmatch(r"([A-Za-z0-9]{6,})", text)
    if not m:
        page.flash(request["token"], "bad", "That doesn't hold a sign-in code. Paste the whole address of the error page, "
                                             "which has code= in it.")
        raise back("/caltopo")
    c = page.client(cfg)
    try:
        cred = await c.activate(m.group(1))
    except CalTopoError as e:
        page.flash(request["token"], "bad", f"CalTopo didn't accept the code: {e}. The code works once and expires quickly: "
                                             "do the steps again and paste the new address straight away.")
        raise back("/caltopo")
    finally:
        await c.close()
    cc = cfg["caltopo"]
    if not ACCOUNT_ID.fullmatch(cred["account"]):
        page.flash(request["token"], "bad", "CalTopo's answer didn't hold an account ID the bridge can use.")
        raise back("/caltopo")
    started = _save_credential(page, request, {cc["credential_id_env"]: cred["id"], cc["credential_secret_env"]: cred["key"]},
                               {"team_id": cred["account"]})
    page.map_list = (0.0, [], "")
    page.flash(request["token"], "good", f"Connected to CalTopo account {cred['account']}. The bridge picks this up within a "
                                         "few seconds." + (" It had stopped because CalTopo refused the old credential: it "
                                                           "is started again." if started else "")
               + " Next, on the Maps screen, tick what goes from TAK to each map.")
    raise back("/caltopo")


async def caltopo_forget(request: web.Request) -> web.Response:
    page = page_of(request)
    cc = page.cfg()["caltopo"]
    try:
        page.store.forget([cc["credential_id_env"], cc["credential_secret_env"]])
    except SecretsUnreadable as e:
        page.flash(request["token"], "bad", str(e))
        raise back("/caltopo")
    page.map_list = (0.0, [], "")
    page.flash(request["token"], "good", "Forgot the saved CalTopo credential. The bridge picks this up within a few seconds.")
    raise back("/caltopo")


async def caltopo_test(request: web.Request) -> web.Response:
    page = page_of(request)
    if page.too_soon("caltopo-test"):
        page.flash(request["token"], "bad", "Wait a few seconds before testing again.")
        raise back("/caltopo")
    if not page.cfg()["caltopo"]["team_id"]:
        page.flash(request["token"], "info", "No CalTopo account is connected, so there is nothing to sign in to. "
                                             "Maps added by their ID on the Maps screen don't need one.")
        raise back("/caltopo")
    c = page.client()
    try:
        maps = await c.list_maps()
        page.flash(request["token"], "good", f"Signed in to CalTopo and read the list of maps ({len(maps)}).")
    except CalTopoError as e:
        page.flash(request["token"], "bad", f"CalTopo test failed: {e}")
    finally:
        await c.close()
    raise back("/caltopo")


# --- maps -------------------------------------------------------------------------------------------

async def _team_maps(page: Page, refresh: bool) -> tuple[list[dict], str]:
    when, maps, err = page.map_list
    if refresh and page.too_soon("map-list"):
        refresh = False                  # read a few seconds ago: show that, rather than ask CalTopo again
    if refresh or time.time() - when > 300:
        c = page.client()
        try:
            maps, err = await c.list_maps(), ""
        except CalTopoError as e:
            maps, err = [], str(e)
        finally:
            await c.close()
        page.map_list = (time.time(), maps, err)
    return maps, err


def _map_form(cfg: dict, mid: str, title: str, followed: dict | None, extra: str = "") -> str:
    ms = map_settings(cfg, followed or {"id": mid, "title": title})
    chans = list(cfg["tak"]["channels"]) or ["main"]
    p = h(f"m.{mid}.")       # escaped: a map ID typed into config.yaml by hand isn't checked

    def sel(name, options, words, cur):
        return f'<select name="{p}{name}">' + "".join(
            f'<option value="{h(o)}"{" selected" if o == cur else ""}>{h(words.get(o, o) if words else o)}</option>' for o in options) + "</select>"
    shows = "".join(f'<label class="inline"><input type="checkbox" name="{p}show.{k}"{" checked" if ms["show"].get(k) else ""}>'
                    f"{SHOW_WORDS[k]}</label>" for k in SHOW_KEYS)
    # Kept out of the text below: Python 3.11 allows no backslash (such as \') inside an f-string's braces.
    same_map = {"": "the map's TAK connection"}
    return f"""<details class="map"{' open' if followed else ''}><summary>
<label class="inline"><input type="checkbox" name="follow" value="{h(mid)}"{' checked' if followed else ''}>
<b>{h(title)}</b></label> <span class="small">{h(mid)}{extra}</span></summary>
<input type="hidden" name="{p}title" value="{h(title)}">
<div class="row"><label>Direction{sel('direction', DIRECTIONS, DIRECTION_WORDS, ms['direction'])}
<span class="hint">TAK users reach CalTopo through the locators on each map (see To CalTopo).</span></label>
<label>TAK connection{sel('channel', chans, None, ms['channel'])}</label>
<label>Live tracks go out on{sel('tracks_channel', [''] + chans, {'': 'the same connection'}, ms['tracks_channel'])}</label></div>
<h3>What comes into TAK</h3><div class="checks">{shows}</div>
<div class="row"><label>Live tracks show{sel('track_display', TRACK_DISPLAYS, DISPLAY_WORDS, ms['track_display'])}</label>
<label>Trail length (minutes)<input type="number" name="{p}trail_minutes" min="1" max="1440" value="{h(ms['trail_minutes'])}"></label>
<label>Live track dot color{sel('live_track_team', ('',) + TEAM_COLORS, {'': 'None (ground unit symbol)'}, ms['live_track_team'])}</label>
<label>Drop a live track after no report for (minutes)<input type="number" name="{p}live_minutes" min="1" max="1440" value="{h(ms['live_minutes'])}"></label></div>
<div class="row"><label>Only these folders<input name="{p}folders_only" value="{h(', '.join(ms['folders_only']))}" placeholder="all folders">
<span class="hint">CalTopo folder names, separated by commas</span></label>
<label>Never these folders<input name="{p}folders_skip" value="{h(', '.join(ms['folders_skip']))}"></label>
<label>Skip items unchanged for (hours)<input type="number" name="{p}max_age_hours" min="0" value="{h(ms['max_age_hours'])}">
<span class="hint">0 = off</span></label></div>
<h3>What goes from TAK to this map</h3>
<p><label class="inline"><input type="checkbox" name="{p}send_tak_items"{' checked' if ms['send_tak_items'] else ''}>
Markers, lines and areas that TAK users draw</label></p>
<div class="row"><label>Taken from TAK connection{sel('tak_items_from', [''] + chans, same_map, ms['tak_items_from'])}
<span class="hint">Whatever TAK users share with that connection's TAK group goes to this map. Use a group just for this
if only some items should reach CalTopo.</span></label>
<label>Into the CalTopo folder<input name="{p}tak_items_folder" value="{h(ms['tak_items_folder'])}">
<span class="hint">Made if it isn't there. Empty = no folder.</span></label></div>
<p class="small">Needs your CalTopo account connected on the <a href="/caltopo">CalTopo</a> screen, edit rights on the map,
and the direction set to both ways or TAK to CalTopo. Edits and deletes in TAK follow. Items from feeds in the
same TAK group (aircraft, satellites and so on) are left out: only what a TAK user made is sent. Circles,
ellipses, arrows, routes, and range and bearing lines drawn in TAK aren't sent.</p></details>"""


async def maps_page(request: web.Request) -> web.Response:
    page = page_of(request)
    cfg = page.cfg()
    listed = bool(cfg["caltopo"]["team_id"])
    team, err = await _team_maps(page, request.query.get("refresh") == "1") if listed else ([], "")
    followed = {str(m.get("id")): m for m in cfg["maps"] if m.get("id")}
    forms = []
    seen = set()
    for m in team:
        if not MAP_ID.fullmatch(str(m.get("id") or "")):
            continue                     # not a CalTopo map ID: never put it in the page
        seen.add(m["id"])
        forms.append(_map_form(cfg, m["id"], m["title"], followed.get(m["id"]), f" &middot; {h(m['folder'])}" if m["folder"] else ""))
    for mid, m in followed.items():
        if mid not in seen:
            forms.append(_map_form(cfg, mid, m.get("title") or mid, m, " &middot; not in your list of maps" if listed else ""))
    if not listed:
        note = ('<div class="flash info">Add each map by its ID below. To pick maps from a list of yours instead, '
                'connect your CalTopo account on the <a href="/caltopo">CalTopo</a> screen.</div>')
    elif err:
        note = (f'<div class="flash bad">Your list of maps couldn\'t be read: {h(err)}. Check the CalTopo screen, '
                "or add a map by its ID below.</div>")
    else:
        note = ""
    reread = ' <a href="/maps?refresh=1">Read the map list again</a>' if listed else ""
    body = f"""{note}<form method="post" action="/maps" class="card">{csrf(request)}
<p class="small">Tick each map the bridge should follow, then open it to choose what comes into TAK.{reread}</p>
{''.join(forms) or '<p>No maps yet.</p>'}
<h3>Add a map by its ID</h3>
<div class="row"><label>Map ID<input name="add_id" placeholder="the code after caltopo.com/m/"></label>
<label>Name to show<input name="add_title"></label></div>
<button>Save maps</button></form>"""
    return layout(request, "Maps", body)


def _words(v: str) -> list[str]:
    return [w.strip() for w in str(v or "").split(",") if w.strip()]


def _int(v, default: int, lo: int = 0, hi: int = 100000) -> int:
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return default


async def maps_save(request: web.Request) -> web.Response:
    page, f = page_of(request), request["form"]
    out = []
    cfg = page.cfg()
    # Settings typed into the settings file for a map that this screen doesn't show (such as label_prefix)
    # are kept as they were. The screen's own choices are laid over them.
    before = {str(m.get("id")): m for m in cfg["maps"] if isinstance(m, dict)}
    names = list(cfg["tak"]["channels"])
    chans = set(names)
    # Maps go out on "main" unless told otherwise. When there is no connection by that name, the settings would
    # name one that doesn't exist and the bridge couldn't use them: use the first connection instead.
    first = "main" if "main" in chans or not names else names[0]

    def chan(v, default):
        return v if v in chans or v == "" else default
    for mid in dict.fromkeys(v for v in f.getall("follow", []) if isinstance(v, str)):   # each map once, in order
        if not MAP_ID.fullmatch(mid):
            continue
        p = f"m.{mid}."
        out.append(dict(before.get(mid, {})) | {
            "id": mid, "title": NAME_CONTROL.sub("", _field(f, p + "title")).strip()[:200] or mid,
            "direction": _field(f, p + "direction") if _field(f, p + "direction") in DIRECTIONS else "both",
            "channel": chan(_field(f, p + "channel") or "", first) or first,
            "tracks_channel": chan(_field(f, p + "tracks_channel") or "", ""),
            "show": {k: bool(_field(f, p + "show." + k)) for k in SHOW_KEYS},
            "track_display": _field(f, p + "track_display") if _field(f, p + "track_display") in TRACK_DISPLAYS else "trail",
            "trail_minutes": _int(_field(f, p + "trail_minutes"), MAP_DEFAULTS["trail_minutes"], 1, 1440),
            "live_minutes": _int(_field(f, p + "live_minutes"), MAP_DEFAULTS["live_minutes"], 1, 1440),
            "live_track_team": _field(f, p + "live_track_team") if _field(f, p + "live_track_team") in TEAM_COLORS else "",
            "folders_only": _words(_field(f, p + "folders_only")),
            "folders_skip": _words(_field(f, p + "folders_skip")),
            "max_age_hours": _int(_field(f, p + "max_age_hours"), 0),
            "send_tak_items": bool(_field(f, p + "send_tak_items")),
            "tak_items_from": chan(_field(f, p + "tak_items_from") or "", ""),
            "tak_items_folder": (_field(f, p + "tak_items_folder") or "").strip()[:100],
        })
    add = (_field(f, "add_id") or "").strip()
    if "/m/" in add:
        add = add.split("/m/", 1)[1].split("/")[0].split("#")[0].split("?")[0]
    if add and add not in {m["id"] for m in out}:      # a map's link for one already followed isn't added twice
        if not MAP_ID.fullmatch(add):
            page.flash(request["token"], "bad", f"{add!r} isn't a CalTopo map ID. It's the letters and digits after caltopo.com/m/.")
            raise back("/maps")
        out.append({"id": add, "title": NAME_CONTROL.sub("", _field(f, "add_title")).strip()[:200] or add}
                   | ({"channel": first} if first != "main" else {}))
    data = page.local()
    data["maps"] = out
    page.write_local(data)
    page.flash(request["token"], "good", f"Saved: following {len(out)} map{'s' if len(out) != 1 else ''}. "
                                         "The bridge picks the change up within a few seconds.")
    raise back("/maps")


# --- TAK users to CalTopo ---------------------------------------------------------------------------

def _float(v, lo: float, hi: float) -> float:
    try:
        x = float(str(v).strip())
    except (TypeError, ValueError):
        return 0.0
    return x if lo <= x <= hi else 0.0


def _checks(tc: dict, st: dict | None, tcs: dict) -> str:
    """Plain steps that say what is working and what to do next."""
    def line(ok, text):
        mark = '<span class="dot good"></span>' if ok else '<span class="dot bad"></span>'
        return f"<li>{mark}{text}</li>"
    out = []
    if not tc["enabled"]:
        out.append(line(False, "Sending is turned off. Tick <b>Send TAK users to CalTopo</b> below and press Save."))
        return f'<div class="card"><h2>Checks</h2><ul class="lights">{"".join(out)}</ul></div>'
    out.append(line(True, "Sending is turned on."))
    if st is None:
        out.append(line(False, "The bridge isn't running, or is still waiting for its settings, so nothing can be "
                              "checked. See <a href=\"/status\">Status</a>."))
        return f'<div class="card"><h2>Checks</h2><ul class="lights">{"".join(out)}</ul></div>'
    heard = tcs.get("heard") or {}
    for name, c in st["tak"].items():
        got, plis = c.get("received", 0), heard.get(name, 0)
        kinds = ", ".join(f"{t} ({n})" for t, n in (c.get("types") or {}).items())
        if not c["connected"]:
            out.append(line(False, f"TAK connection <b>{h(name)}</b> isn't connected. See the <a href=\"/tak\">TAK</a> screen."))
        elif not got:
            out.append(line(False, f"TAK connection <b>{h(name)}</b> is connected, but TAK Server hasn't sent the bridge anything yet. "
                            "Some TAK Servers only pass users' positions to a connection that shows up as a contact: tick "
                            "<b>Show the bridge in TAK as a contact</b> below, give it a spot, and press Save. "
                            "Also check that the bridge's certificate is in the same TAK group as your users."))
        elif not plis:
            out.append(line(False, f"TAK connection <b>{h(name)}</b> has received {got} messages from TAK Server, but no TAK "
                            "user positions. The bridge's certificate is probably not in the same TAK group as your users. "
                            "After you change its groups on the TAK Server, press <b>Restart</b> on the "
                            '<a href="/status">Status</a> screen, because TAK Server only applies groups when the bridge connects. '
                            f'<br><span class="small">Received: {h(kinds)}</span>'))
        else:
            out.append(line(True, f"TAK connection <b>{h(name)}</b> is hearing TAK users ({plis} positions so far)."))
    users = tcs.get("users") or []
    chosen = [u for u in users if u["chosen"]]
    if users and not chosen:
        out.append(line(False, "TAK users are heard, but none of them is chosen. Check <b>Which TAK users</b> below."))
    elif chosen:
        clashes = [u for u in chosen if u.get("clash") and u["clash"] != u["callsign"]]
        if clashes:
            pairs = "; ".join(f"<b>{h(u['clash'])}</b> and <b>{h(u['callsign'])}</b>" for u in clashes)
            out.append(line(False, "Some TAK users have callsigns that make the same locator ID, so only the first one seen is "
                            f"sent: {pairs}. Give one of each pair a different callsign in TAK."))
        twice = sorted({u["callsign"] for u in chosen if u.get("clash") and u["clash"] == u["callsign"]})
        if twice:
            out.append(line(False, "These callsigns are reporting from two devices at once, so only the first device is sent: "
                            f"{', '.join(f'<b>{h(c)}</b>' for c in twice)}."))
        sent = [u for u in chosen if u["sent"]]
        err = f' CalTopo said: {h(tcs.get("error"))}' if tcs.get("error") else ""
        out.append(line(bool(sent), f"{len(sent)} of {len(chosen)} chosen TAK users have been sent to CalTopo.{err}"))
        no_id = ", ".join(f"<b>{h(u['callsign'])}</b>" for u in chosen if u.get("no_id"))
        if no_id:
            out.append(line(False, "These callsigns have no letters A to Z or digits, so they can't be made into a locator ID "
                            f"and aren't sent: {no_id}. Add a letter A to Z or a digit to each callsign in TAK."))
        missing = [u for u in chosen if not u["maps"] and not u.get("clash") and not u.get("no_id")]
        if missing:
            ids = ", ".join(f"<code>{h(u['locator'])}</code>" for u in missing)
            out.append(line(False, "These users aren't on any of the bridge's maps yet. Add a locator for each on a CalTopo map "
                            f"(steps at the bottom of this screen): {ids}"))
        else:
            out.append(line(True, "Every chosen TAK user has a locator on a map."))
    return f'<div class="card"><h2>Checks</h2><ul class="lights">{"".join(out)}</ul></div>'


def _new_key() -> str:
    return "TAK" + "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(8))


async def to_caltopo_page(request: web.Request) -> web.Response:
    page = page_of(request)
    cfg = page.cfg()
    tc = cfg["to_caltopo"]
    key = clean(tc["connect_key"])
    try:
        st = json.loads(Path(cfg.get("status_file") or "").read_text(encoding="utf-8"))
        live = time.time() - st.get("time", 0) < 30 and "tak" in st
    except (OSError, ValueError):
        st, live = {}, False
    tcs = (st.get("to_caltopo") or {}) if live else {}
    users = tcs.get("users", [])
    chans = list(cfg["tak"]["channels"])
    ch_boxes = "".join(f'<label class="inline"><input type="checkbox" name="channels" value="{h(c)}"'
                       f'{" checked" if c in tc["channels"] else ""}> {h(c)}</label>' for c in chans)
    rows = ""
    for u in users:
        maps = h(", ".join(u["maps"])) or '<span class="missing">no map yet</span>'
        sent = (f'yes, {u["sent"]} so far, last {_ago(u["sent_at"])}' if u["sent"] else "waiting") if u["chosen"] else "not chosen"
        if u.get("no_id") and u["chosen"]:
            sent = '<span class="missing">not sent: the callsign has no letters A to Z or digits</span>'
            maps = ""
        elif u.get("clash") and u["chosen"]:
            sent = ('<span class="missing">not sent: the same callsign on another device is sent</span>'
                    if u["clash"] == u["callsign"] else
                    f'<span class="missing">not sent: {h(u["clash"])} has the same locator ID</span>')
        rows += (f'<tr><td>{h(u["callsign"])}</td><td>{h(u["group"])}</td><td><code>{h(u["locator"])}</code></td>'
                 f'<td>{sent}</td><td>{maps}</td>'
                 f'<td>{_ago(u["seen"])}</td></tr>')
    if not live:
        table = ("<p>The bridge isn't running, or is still waiting for its settings, so there's no list of TAK "
                 'users yet. See <a href="/status">Status</a>.</p>')
    elif not users:
        table = ("<p>No TAK users seen yet. The bridge sees the users whose positions TAK Server sends to its "
                 "certificate's group. If you expect someone here, check they share a group with the bridge's certificate.</p>")
    else:
        table = ("<table><tr><th>Callsign</th><th>Team</th><th>Locator ID</th><th>Sent to CalTopo</th>"
                 f"<th>On maps</th><th>Last seen</th></tr>{rows}</table>")
    body = _checks(tc, st if live else None, tcs) + f"""<div class="flash info">This sends the positions of TAK users to CalTopo through CalTopo's tracker link.
It needs no Team account and no sign-in. A TAK user shows on a CalTopo map only once that map has a locator for them,
which you add in CalTopo (steps below). The bridge doesn't send these users back into TAK, so nobody shows twice.</div>
<form method="post" action="/to-caltopo" class="card">{csrf(request)}
<h2>Settings</h2>
<p><label class="inline"><input type="checkbox" name="enabled" value="1"{" checked" if tc["enabled"] else ""}> Send TAK users to CalTopo</label></p>
<label>Connect key<input name="connect_key" value="{h(key or _new_key())}" pattern="[A-Za-z0-9]+" required>
<span class="hint">Letters and digits only. Every locator ID starts with it. A new one was made for you if this was empty.
It isn't a secret from anyone who can open your maps: every locator's ID shows it, so anyone who can view a
map can send positions to its locators. Keep maps with locators shared only with your team. If one was ever
shared with anyone who has the link, change this key; every locator in CalTopo then has to be made again.</span></label>
<h3>Which TAK users</h3>
<p><label class="inline"><input type="radio" name="users" value="all"{" checked" if tc["users"] == "all" else ""}> Everyone the bridge sees</label>
<label class="inline"><input type="radio" name="users" value="chosen"{" checked" if tc["users"] == "chosen" else ""}> Only these:</label></p>
<div class="row"><label>Callsigns<input name="callsigns" value="{h(", ".join(tc["callsigns"]))}">
<span class="hint">Separated by commas, for example ALPHA-1, Medic 2</span></label>
<label>TAK teams (colors)<input name="groups" value="{h(", ".join(tc["groups"]))}">
<span class="hint">Everyone in these teams, for example Cyan, Red</span></label></div>
<h3>How often</h3>
<div class="row"><label>Send each user at most every (seconds)<input type="number" name="every_seconds" min="2" max="3600" value="{h(tc["every_seconds"])}"></label>
<label>Unless they moved less than (meters)<input type="number" name="min_move_meters" min="0" max="10000" value="{h(tc["min_move_meters"])}"></label>
<label>Still send someone who isn't moving every (seconds)<input type="number" name="still_seconds" min="10" max="3600" value="{h(tc["still_seconds"])}"></label></div>
<h3>Show the bridge in TAK</h3>
<p class="small">Some TAK Servers only pass users' positions to a connection that reports a position of its own.
If the checks above say the bridge hears nothing from TAK, tick this. The bridge then shows in TAK as a contact
at the spot you give.</p>
<p><label class="inline"><input type="checkbox" name="announce" value="1"{" checked" if tc["announce"] else ""}> Show the bridge in TAK as a contact</label></p>
<div class="row"><label>Name in TAK<input name="announce_callsign" value="{h(tc["announce_callsign"])}"></label>
<label>Latitude<input name="announce_lat" value="{h(tc["announce_lat"] or "")}" placeholder="36.1627"></label>
<label>Longitude<input name="announce_lon" value="{h(tc["announce_lon"] or "")}" placeholder="-86.7816"></label></div>
{f'<h3>Listen on</h3><p class="small">Which TAK connections to take users from. None ticked means all of them.</p><p>{ch_boxes}</p>' if len(chans) > 1 else ''}
<button>Save</button></form>
<div class="card"><h2>TAK users</h2>{table}</div>
<div class="card"><h2>Adding a TAK user to a CalTopo map</h2><ol>
<li>Open the map in CalTopo.</li>
<li>Choose <b>Add</b>, then <b>Locator</b>.</li>
<li>For the type, pick <b>Live Track - Fleet, Email, Other</b>.</li>
<li>For the ID, type the user's locator ID from the table above, for example <code>{h(key or "KEY")}-ALPHA1</code>.
It is the connect key, a dash, and the callsign in capitals with spaces and symbols left out.</li>
<li>Give it a name (the callsign is a good choice) and save.</li></ol>
<p class="small">The track starts moving the next time that user's position comes in. The "On maps" column above
fills in within a minute. Set a map to "TAK to CalTopo only" on the Maps screen if nothing from that map should go to TAK.</p></div>"""
    return layout(request, "To CalTopo", body)


async def to_caltopo_save(request: web.Request) -> web.Response:
    page, f = page_of(request), request["form"]
    key = clean(_field(f, "connect_key"))[:32]
    if not key:
        page.flash(request["token"], "bad", "The connect key needs at least one letter or digit.")
        raise back("/to-caltopo")
    chans = [c for c in f.getall("channels", []) if isinstance(c, str) and c in page.cfg()["tak"]["channels"]]
    lat, lon = _float(_field(f, "announce_lat"), -90, 90), _float(_field(f, "announce_lon"), -180, 180)
    page.update_local("to_caltopo", {
        "enabled": bool(_field(f, "enabled")), "connect_key": key,
        "users": "chosen" if _field(f, "users") == "chosen" else "all",
        "callsigns": _words(_field(f, "callsigns")), "groups": _words(_field(f, "groups")), "channels": chans,
        "every_seconds": _int(_field(f, "every_seconds"), 10, 2, 3600),
        "min_move_meters": _int(_field(f, "min_move_meters"), 5, 0, 10000),
        "still_seconds": _int(_field(f, "still_seconds"), 60, 10, 3600),
        "announce": bool(_field(f, "announce")) and bool(lat or lon),
        "announce_callsign": (_field(f, "announce_callsign") or "").strip()[:80] or "CalTopo Bridge",
        "announce_lat": lat, "announce_lon": lon,
    })
    if _field(f, "announce") and not (lat or lon):
        page.flash(request["token"], "bad", "To show the bridge in TAK, give it a latitude and longitude.")
    page.flash(request["token"], "good", "Saved. The bridge picks the change up within a few seconds.")
    raise back("/to-caltopo")


# --- TAK ------------------------------------------------------------------------------------------

async def tak_page(request: web.Request) -> web.Response:
    page = page_of(request)
    cfg = page.cfg()
    t = cfg["tak"]
    ca = certs.describe_file(t["ca_file"])

    def describe(d):
        if "problem" in d:
            return f'<span class="missing">{h(d["problem"])}</span>'
        warn = (' <span class="missing">expired: TAK Server refuses it</span>' if d["days_left"] < 0
                else ' <span class="warn">expires soon</span>' if d["days_left"] < 30 else "")
        return f'{h(d["name"])}, from {h(d["issuer"])}, until {h(d["expires"])}{warn}'
    chans = ""
    # The name to offer: a connection still waiting for its certificate (settings made from the example file
    # name "main" before any certificate is loaded), or "main" when there are none yet.
    offer = "" if t["channels"] else "main"
    for name, ch in t["channels"].items():
        d = certs.describe_file(ch["cert_file"])
        if "problem" in d and not offer:
            offer = name
        chans += f"""<tr><td><b>{h(name)}</b></td><td>{describe(d)}</td>
<td><form method="post" action="/tak/channel/remove" class="inline">{csrf(request)}<input type="hidden" name="name" value="{h(name)}">
<button class="danger small-btn">Remove</button></form></td></tr>"""
    body = f"""<form method="post" action="/tak" class="card">{csrf(request)}<h2>Server</h2>
<div class="row"><label>TAK Server address<input name="host" value="{h(t['host'])}" placeholder="tak.example.org" required></label>
<label>Port<input type="number" name="port" value="{h(t['port'])}" required><span class="hint">Usually 8089 (TLS streaming)</span></label></div>
<button>Save</button></form>
<form method="post" action="/tak/ca" enctype="multipart/form-data" class="card">{csrf(request)}<h2>Server certificate authority</h2>
<p>Now: {describe(ca)}</p>
<div class="row"><label>File from the TAK admin (truststore .p12, or .pem)<input type="file" name="file" required></label>
<label>Its password (for a .p12)<input type="password" name="pw" autocomplete="off"></label></div>
<button>Load</button></form>
<div class="card"><h2>Connections</h2>
<p class="small">Each connection uses its own client certificate. The TAK group its items reach is set by that certificate
on the TAK Server. Add a second connection to send live tracks to a group of their own.</p>
{'<table><tr><th>Name</th><th>Certificate</th><th></th></tr>' + chans + '</table>' if chans else '<p>No connections yet.</p>'}
<form method="post" action="/tak/channel" enctype="multipart/form-data">{csrf(request)}<h3>Add or replace a connection</h3>
<div class="row"><label>Name<input name="name" value="{h(offer)}" placeholder="main, tracks..." required></label>
<label>Client certificate (.p12 from TAK Server, or .pem)<input type="file" name="file" required></label>
<label>Key file (only with a .pem)<input type="file" name="key"></label>
<label>Certificate password<input type="password" name="pw" autocomplete="off"></label></div>
<button>Load</button></form></div>
<form method="post" action="/tak/test" class="card">{csrf(request)}<h2>Test</h2>
<p class="small">Connects to TAK once with each connection's certificate, waits a few seconds to see that TAK Server
accepts it, then disconnects. Nothing is sent.</p>
<button class="test">Test the TAK connections</button></form>"""
    return layout(request, "TAK", body)


def _rel(page: Page, p: Path) -> str:
    try:
        return str(p.relative_to(page.folder)).replace("\\", "/")
    except ValueError:
        return str(p)


async def tak_save(request: web.Request) -> web.Response:
    page, f = page_of(request), request["form"]
    host = _field(f, "host").strip()
    why = host_problem(host)
    if why:
        page.flash(request["token"], "bad", f"The TAK Server address {why}.")
        raise back("/tak")
    page.update_local("tak", {"host": host, "port": _int(_field(f, "port"), 8089, 1, 65535)})
    page.flash(request["token"], "good", "Saved. The bridge reconnects with the new settings within a few seconds.")
    raise back("/tak")


async def tak_ca(request: web.Request) -> web.Response:
    page, f = page_of(request), request["form"]
    up = f.get("file")
    try:
        out = page.folder / "certs" / "tak-ca.pem"
        d = certs.save_ca(up.file.read(), _field(f, "pw"), up.filename or "", out)
        page.update_local("tak", {"ca_file": _rel(page, out)})
        page.flash(request["token"], "good", f"Loaded {d['count']} certificate(s), first: {d['name']}.")
    except (certs.CertError, AttributeError) as e:
        page.flash(request["token"], "bad", f"Couldn't load that file: {e}")
    raise back("/tak")


async def tak_channel(request: web.Request) -> web.Response:
    page, f = page_of(request), request["form"]
    name = "".join(ch for ch in (_field(f, "name") or "").strip().lower() if ch.isascii() and (ch.isalnum() or ch in "-_"))[:40]
    up, key = f.get("file"), f.get("key")
    if not name or not getattr(up, "file", None):
        page.flash(request["token"], "bad", "Give the connection a name and choose its certificate file.")
        raise back("/tak")
    try:
        key_data = key.file.read() if getattr(key, "file", None) else None
        pem, kp, d = certs.save_client(up.file.read(), _field(f, "pw"), page.folder / "certs", f"caltopo-{name}",
                                       key_data=key_data or None, filename=up.filename or "")
        data = page.local()
        tak = data.setdefault("tak", {})
        chans = tak.get("channels") if isinstance(tak.get("channels"), dict) else {}
        chans[name] = {"cert_file": _rel(page, pem), "key_file": _rel(page, kp), "key_password_env": ""}
        tak["channels"] = chans
        page.write_local(data)
        page.flash(request["token"], "good", f"Connection {name} now uses {d['name']} (until {d['expires']}).")
    except certs.CertError as e:
        page.flash(request["token"], "bad", f"Couldn't load that certificate: {e}")
    raise back("/tak")


async def tak_channel_remove(request: web.Request) -> web.Response:
    page, f = page_of(request), request["form"]
    name = _field(f, "name")
    cfg = page.cfg()
    used = [str(m.get("title") or m.get("id")) for m in cfg["maps"]
            if name in (map_settings(cfg, m)["channel"], map_settings(cfg, m)["tracks_channel"],
                        map_settings(cfg, m)["tak_items_from"])]
    if name in cfg["to_caltopo"]["channels"]:
        used.append("the To CalTopo screen")
    if used:
        page.flash(request["token"], "bad", f"Connection {name} is used by {', '.join(map(str, used))}. Change those maps first.")
        raise back("/tak")
    if name not in cfg["tak"]["channels"]:
        raise back("/tak")
    data = page.local()
    chans = (data.get("tak") or {}).get("channels") or {}
    chans[name] = {"__delete__": True}
    data.setdefault("tak", {})["channels"] = chans
    page.write_local(data)        # first: if it can't be saved, the connection keeps its certificate
    # Take its certificate and key (and their earlier copies) off the disk too, if the page put them there: only
    # the names the page gives them (caltopo-<name>.pem and .key). A certificate placed in certs/ by hand, such as
    # config.example.yaml's certs/caltopo.pem and .key, is the user's own and stays.
    certs_dir = (page.folder / "certs").resolve()
    made_here = {f"caltopo-{name}.pem", f"caltopo-{name}.key"}
    in_use = {Path(c.get(k)).resolve() for n, c in cfg["tak"]["channels"].items() if n != name
              for k in ("cert_file", "key_file") if c.get(k)}
    for f in (cfg["tak"]["channels"][name].get("cert_file"), cfg["tak"]["channels"][name].get("key_file")):
        p = Path(f).resolve() if f else None
        if p and p.parent == certs_dir and p.name in made_here and p not in in_use:
            for old in [p, *p.parent.glob(p.name + ".*.old")]:
                old.unlink(missing_ok=True)
    page.flash(request["token"], "good", f"Removed connection {name}.")
    raise back("/tak")


async def tak_test(request: web.Request) -> web.Response:
    from caltopo_tak_bridge.tak import probe
    page = page_of(request)
    if page.too_soon("tak-test"):
        page.flash(request["token"], "bad", "Wait a few seconds before testing again.")
        raise back("/tak")
    cfg = page.cfg()
    t = cfg["tak"]
    for name, ch in t["channels"].items():
        # Waits a moment after signing in: with TLS 1.3, TAK Server turns a certificate away only then.
        problem = await probe(t, ch, page.store.get(ch.get("key_password_env", "")))
        if problem:
            page.flash(request["token"], "bad", f"{name}: couldn't connect: {problem}")
        else:
            page.flash(request["token"], "good", f"{name}: connected to {t['host']}:{t['port']}, and TAK Server "
                                                 "accepted the certificate.")
    if not t["channels"]:
        page.flash(request["token"], "bad", "There are no connections to test yet.")
    raise back("/tak")


def _seen_callsigns(cfg: dict) -> list[str]:
    """TAK users the bridge has heard lately (To CalTopo keeps the list), to offer on the Icons screen."""
    try:
        st = json.loads(Path(cfg.get("status_file") or "").read_text(encoding="utf-8"))
        users = ((st.get("to_caltopo") or {}).get("users") or []) if time.time() - st.get("time", 0) <= 300 else []
        return sorted({str(u.get("callsign") or "") for u in users if isinstance(u, dict)} - {""}, key=str.lower)[:500]
    except (OSError, ValueError, AttributeError, TypeError):
        return []


async def icons_page(request: web.Request) -> web.Response:
    page = page_of(request)
    cfg = page.cfg()
    t = cfg["tak"]
    n = iconpack.count()
    chans = list(t["channels"])
    if not n:
        have = ('<p><span class="missing">The CalTopo icon set is missing from this copy of the bridge</span> '
                f'(caltopo_tak_bridge/iconsets/{h(iconpack.ICONSET_ZIP.name)}). Download the bridge again to restore it.</p>')
    else:
        have = f"<p>This copy of the bridge includes the CalTopo icon set ({n} icons).</p>"
    sel = ("<select name=\"channel\">" + "".join(f'<option value="{h(c)}">{h(c)}</option>' for c in chans) + "</select>"
           if chans else '<span class="missing">no TAK connections yet (TAK screen)</span>')
    seen = _seen_callsigns(cfg)
    options = "".join(f'<option value="{h(c)}"></option>' for c in seen)
    off = "" if n and chans else " disabled"
    body = f"""<form method="post" action="/icons" class="card">{csrf(request)}<h2>CalTopo icons in TAK</h2>
<label class="inline"><input type="checkbox" name="caltopo_icons"{" checked" if t["caltopo_icons"] else ""}>
Show CalTopo markers with CalTopo's own pictures (the CalTopo icon set)</label>
<p class="small">To show them, every TAK device that shows the maps, and CloudTAK, needs the icon set installed.
When this is off, markers get the nearest icon from the standard TAK icon sets.</p>
<button>Save</button></form>
<div class="card"><h2>Get the icon set</h2>{have}
<p><a href="/icons/{h(iconpack.ICONSET_NAME)}" download>Download the icon set</a>
<span class="small">In CloudTAK, use Iconsets, then Zip Upload. ATAK can import it as it is.</span></p>
<p><a href="/icons/{h(iconpack.PACKAGE_NAME)}" download>Download it as a data package</a>
<span class="small">In ATAK, import it or share it like any other data package.</span></p></div>
<form method="post" action="/icons/upload" class="card">{csrf(request)}<h2>Push to TAK Server</h2>
<p class="small">This pushes the data package to TAK Server. It shows under Data Packages, where users in the
connection's TAK groups can download it. If TAK Server already has it, nothing changes.</p>
<div class="row"><label>TAK connection{sel}</label>
<label>TAK Server web port<input type="number" name="api_port" value="{h(t['api_port'])}" min="1" max="65535" required>
<span class="hint">Usually 8443</span></label></div>
<button{off}>Push to TAK Server</button></form>
<form method="post" action="/icons/send" class="card">{csrf(request)}<h2>Send to a TAK user</h2>
<p class="small">This pushes the data package to TAK Server, then asks the user's ATAK to download and import it. The
user needs to be connected, in a TAK group that the connection reaches. CloudTAK can't receive it this way, so for
CloudTAK use Zip Upload with the downloaded icon set.</p>
<div class="row"><label>TAK connection{sel}</label>
<label>Callsign<input name="callsign" list="seen-callsigns" maxlength="64" required autocomplete="off"></label></div>
<datalist id="seen-callsigns">{options}</datalist>
<button{off}>Send</button></form>"""
    return layout(request, "Icons", body)


async def icons_save(request: web.Request) -> web.Response:
    page, f = page_of(request), request["form"]
    on = bool(_field(f, "caltopo_icons"))
    page.update_local("tak", {"caltopo_icons": on})
    page.flash(request["token"], "good", "Saved. Within a few seconds the bridge reconnects to TAK and sends the markers "
               "again with " + ("the CalTopo icon set." if on else "the nearest standard TAK icons."))
    raise back("/icons")


def _icon_channel(page: "Page", f) -> tuple[dict, dict, str]:
    cfg = page.cfg()
    name = _field(f, "channel")
    ch = cfg["tak"]["channels"].get(name)
    if not ch:
        raise IconPackError("choose one of the TAK connections")
    return cfg["tak"], ch, name


async def icons_upload(request: web.Request) -> web.Response:
    page, f = page_of(request), request["form"]
    if page.too_soon("icons"):
        page.flash(request["token"], "bad", "Wait a few seconds before trying again.")
        raise back("/icons")
    port = _int(_field(f, "api_port"), 8443, 1, 65535)
    if port != page.cfg()["tak"]["api_port"]:
        page.update_local("tak", {"api_port": port})
    try:
        tak, ch, name = _icon_channel(page, f)
        sha, size, there = await iconpack.upload(tak, ch, page.store.get(ch.get("key_password_env", "")))
        if there:
            page.flash(request["token"], "good", "TAK Server already has the CalTopo icons data package (under Data "
                                                 "Packages), so nothing was pushed.")
        else:
            log.info("icon set data package pushed to TAK Server with connection %s (%d bytes, sha256 %s)", name, size, sha)
            page.flash(request["token"], "good", f"Pushed the CalTopo icons data package to TAK Server ({size // 1024:,} "
                                                 "KB). It's under Data Packages.")
    except IconPackError as e:
        page.flash(request["token"], "bad", f"Couldn't push it to TAK Server: {e}")
    raise back("/icons")


async def icons_send(request: web.Request) -> web.Response:
    page, f = page_of(request), request["form"]
    if page.too_soon("icons"):
        page.flash(request["token"], "bad", "Wait a few seconds before trying again.")
        raise back("/icons")
    callsign = _field(f, "callsign").strip()
    try:
        tak, ch, name = _icon_channel(page, f)
        await iconpack.send(tak, ch, page.store.get(ch.get("key_password_env", "")), callsign)
        log.info("icon set sent to TAK user %r with connection %s", callsign, name)
        page.flash(request["token"], "good", f"Sent to {callsign}. Their ATAK downloads the icons (it may ask them "
                                             "first) and imports them. If nothing shows up, check that they're "
                                             "connected and in a TAK group this connection reaches.")
    except IconPackError as e:
        page.flash(request["token"], "bad", f"Couldn't send it: {e}")
    raise back("/icons")


async def icons_download(request: web.Request) -> web.Response:
    name = request.match_info["name"]
    try:
        data = iconpack.iconset_bytes() if name == iconpack.ICONSET_NAME else iconpack.package_bytes()
    except IconPackError as e:
        page_of(request).flash(request["token"], "bad", f"Couldn't make the download: {e}")
        raise back("/icons")
    return web.Response(body=data, content_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


async def home(request: web.Request) -> web.Response:
    raise back("/status")


async def health(request: web.Request) -> web.Response:
    """For Docker's and infra-TAK's health checks. Says nothing but that the page is up, and its version."""
    return web.json_response({"status": "ok", "version": __version__})


def make_app(page: Page) -> web.Application:
    app = web.Application(middlewares=[security], client_max_size=20 * 1024 * 1024)
    app[PAGE] = page
    app[SESSIONS] = auth.Sessions()
    logging.getLogger("aiohttp.server").addFilter(BROKEN_REQUESTS)      # adding it again changes nothing
    r = app.router
    r.add_get("/", home)
    r.add_get("/health", health)
    r.add_route("*", "/first", first)
    r.add_route("*", "/login", login)
    r.add_post("/logout", logout)
    r.add_get("/status", status)
    r.add_get("/log", log_page)
    r.add_post("/bridge/start", bridge_start)
    r.add_post("/bridge/stop", bridge_stop)
    r.add_post("/bridge/restart", bridge_restart)
    r.add_get("/caltopo", caltopo_page)
    r.add_post("/caltopo", caltopo_save)
    r.add_post("/caltopo/test", caltopo_test)
    r.add_post("/caltopo/connect", caltopo_connect)
    r.add_post("/caltopo/forget", caltopo_forget)
    r.add_get("/maps", maps_page)
    r.add_post("/maps", maps_save)
    r.add_get("/to-caltopo", to_caltopo_page)
    r.add_post("/to-caltopo", to_caltopo_save)
    r.add_get("/tak", tak_page)
    r.add_post("/tak", tak_save)
    r.add_post("/tak/ca", tak_ca)
    r.add_post("/tak/channel", tak_channel)
    r.add_post("/tak/channel/remove", tak_channel_remove)
    r.add_post("/tak/test", tak_test)
    r.add_get("/icons", icons_page)
    r.add_post("/icons", icons_save)
    r.add_post("/icons/upload", icons_upload)
    r.add_post("/icons/send", icons_send)
    r.add_get(f"/icons/{{name:{re.escape(iconpack.ICONSET_NAME)}|{re.escape(iconpack.PACKAGE_NAME)}}}", icons_download)
    r.add_static("/static/", STATIC)
    return app
