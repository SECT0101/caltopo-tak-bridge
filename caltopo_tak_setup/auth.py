"""Signing in to the page: one password, stored only as a scrypt hash."""
from __future__ import annotations

import base64
import hashlib
import hmac
import math
import secrets
import time

N, R, P = 2 ** 14, 8, 1
FAILS_ALLOWED = 5
LOCK_SECONDS = 15 * 60
# For the whole page, whoever is trying: passwords are checked one at a time, and each wrong one holds up the
# next check this long. The lock-out above counts per address, and addresses can be had in numbers (a host
# with many addresses, or a made-up X-Forwarded-For where the page trusts a proxy); this can't. At most this
# many tries wait their turn, one per address; more are turned away.
WRONG_PASSWORD_PAUSE = 1.0
MAX_WAITING_SIGN_INS = 20
# Past this many wrong passwords from anyone in LOCK_SECONDS, each wrong one holds up the next check longer:
# about 12 guesses a minute at most, however many addresses they come from.
MANY_FAILS = 50
MANY_FAILS_PAUSE = 5.0
IDLE_SECONDS = 30 * 60
MAX_SESSION_SECONDS = 12 * 3600   # sign in again after this, even on a screen that refreshes itself
MAX_KEPT = 1000                   # addresses and sign-ins remembered before old ones are tidied away


def password_tag(stored: str) -> str:
    """Stands for the current page password, so a password change ends every older sign-in."""
    return hashlib.sha256((stored or "").encode("utf-8")).hexdigest()[:32]


def client_key(remote: str | None) -> str:
    """Who is signing in, for counting wrong passwords. An IPv6 user usually has a whole block of
    addresses (a /64), so the block is counted, not each address. Every program on the computer itself can
    connect from any 127.x.y.z address, so those all count as one."""
    import ipaddress
    try:
        ip = ipaddress.ip_address((remote or "").split("%")[0])
    except ValueError:
        return remote or "?"
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.is_loopback:
        return "this computer"
    if ip.version == 6:
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode("utf-8"), salt=salt, n=N, r=R, p=P)
    return f"scrypt${N}${R}${P}${base64.b64encode(salt).decode()}${base64.b64encode(h).decode()}"


def check_password(pw: str, stored: str) -> bool:
    try:
        kind, n, r, p, salt, h = stored.split("$")
        if kind != "scrypt":
            return False
        got = hashlib.scrypt(pw.encode("utf-8"), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p))
        return hmac.compare_digest(got, base64.b64decode(h))
    except (ValueError, TypeError):
        return False


def password_problem(pw: str, again: str) -> str | None:
    if len(pw) < 10:
        return "Use at least 10 characters."
    if pw != again:
        return "The two passwords don't match."
    return None


class Sessions:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.live: dict[str, dict] = {}
        self.fails: dict[str, list[float]] = {}
        self.all_fails: list[float] = []      # every wrong password, from anyone, in the last LOCK_SECONDS
        self.known: set[str] = set()          # addresses someone signed in from since the page started

    def locked(self, who: str) -> int:
        """Seconds left before this address may try again (0 = may try now)."""
        now = self.clock()
        recent = [t for t in self.fails.get(who, []) if now - t < LOCK_SECONDS]
        self.fails[who] = recent
        if len(recent) >= FAILS_ALLOWED:
            return max(1, math.ceil(LOCK_SECONDS - (now - recent[-FAILS_ALLOWED])))
        return 0

    def failed(self, who: str) -> None:
        now = self.clock()
        self.fails.setdefault(who, []).append(now)
        self.all_fails = [t for t in self.all_fails if now - t < LOCK_SECONDS][-10 * MANY_FAILS:] + [now]
        if len(self.fails) > MAX_KEPT:
            self._tidy()

    def pause(self) -> float:
        """How long a wrong password holds up the next check: longer while many are coming in."""
        now = self.clock()
        many = sum(1 for t in self.all_fails if now - t < LOCK_SECONDS) > MANY_FAILS
        return MANY_FAILS_PAUSE if many else WRONG_PASSWORD_PAUSE

    def _tidy(self) -> None:
        """Forget wrong passwords older than the lock time and sign-ins that have ended, so memory doesn't
        grow with every address that ever tried."""
        now = self.clock()
        self.fails = {k: v for k, v in self.fails.items() if v and now - v[-1] < LOCK_SECONDS}
        self.live = {k: s for k, s in self.live.items()
                     if now - s["seen"] <= IDLE_SECONDS and now - s["born"] <= MAX_SESSION_SECONDS}

    def start(self, who: str, tag: str = "") -> str:
        self.fails.pop(who, None)
        if len(self.known) < MAX_KEPT:
            self.known.add(who)
        if len(self.live) > MAX_KEPT:
            self._tidy()
        token = secrets.token_urlsafe(32)
        now = self.clock()
        self.live[token] = {"seen": now, "born": now, "csrf": secrets.token_urlsafe(24), "who": who, "tag": tag}
        return token

    def get(self, token: str | None, tag: str = "") -> dict | None:
        s = self.live.get(token or "")
        if not s:
            return None
        now = self.clock()
        if (now - s["seen"] > IDLE_SECONDS or now - s["born"] > MAX_SESSION_SECONDS
                or not hmac.compare_digest(s["tag"], tag)):
            self.live.pop(token, None)
            return None
        s["seen"] = now
        return s

    def end(self, token: str | None) -> None:
        self.live.pop(token or "", None)

    def end_all(self) -> None:
        self.live.clear()
