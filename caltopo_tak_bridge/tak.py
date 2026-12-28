"""One TLS streaming connection to TAK Server per channel, each with its own client certificate."""
from __future__ import annotations

import asyncio
import logging
import ssl
import time
from collections import Counter
from datetime import timedelta
from pathlib import Path

from .backoff import Backoff, GiveUp

log = logging.getLogger("tak")


def days_left(path: str) -> int | None:
    """Days until the first certificate in a .pem file expires (negative once it has), or None if it can't be read."""
    import datetime as dt

    from cryptography import x509
    try:
        cert = x509.load_pem_x509_certificates(Path(path).read_bytes())[0]
    except (OSError, ValueError, IndexError):
        return None
    left = cert.not_valid_after_utc - dt.datetime.now(dt.timezone.utc)
    return left.days if left.total_seconds() >= 0 else -max(1, (-left).days)


def warn_expiry(what: str, path: str) -> None:
    """Say in the log when a certificate has run out or is about to: TAK Server then refuses the bridge, and the
    only sign would otherwise be a connection error."""
    days = days_left(path) if path else None
    if days is None:
        return
    if days < 0:
        log.error("%s (%s) expired %d day(s) ago. TAK Server will refuse it: load a new one on the setup page's "
                  "TAK screen", what, path, -days)
    elif days < 30:
        log.warning("%s (%s) expires in %d day(s). Load a new one on the setup page's TAK screen before then",
                    what, path, days)


def make_ssl_context(tak_cfg: dict, group_cfg: dict, password: str | None = None) -> ssl.SSLContext:
    ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=tak_cfg["ca_file"] or None)
    ctx.check_hostname = bool(tak_cfg.get("verify_hostname", True))
    if not tak_cfg.get("strict_x509", True):
        # Python 3.13+ rejects CA certs without a keyUsage extension. Some TAK Server
        # CAs made with older scripts lack it; this relaxes only that strictness check.
        ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
    # A password is always given, even an empty one: with none, OpenSSL would stop and ask for one on the
    # console when the key has a password, and the bridge would hang there.
    ctx.load_cert_chain(group_cfg["cert_file"], group_cfg["key_file"] or None, password=password or "")
    return ctx


TURNED_DOWN = ("TAK Server turned the bridge away while it was signing in. Most often it doesn't accept the bridge's "
               "certificate: check that it was made by this TAK Server, and isn't revoked or expired.")


def explain(e: BaseException, quick: bool = False) -> str:
    """What to do about a TAK connection error, in plain words ("" when there is nothing more to say).
    quick: the connection ended while signing in or straight after, which is how TAK Server turns a
    certificate away."""
    import socket
    t = f"{type(e).__name__} {e}".lower()
    if isinstance(e, FileNotFoundError):
        return "A certificate file is missing. Load it again on the setup page's TAK screen."
    if "wrong version number" in t or "packet length too long" in t or "record layer failure" in t:
        return "That port doesn't answer with TLS. TAK Server's TLS port is usually 8089 (8087 has no TLS)."
    if "key usage" in t or "authority key identifier" in t or "basic constraints" in t:
        return ("Python 3.13 and newer check certificates more strictly, and the TAK Server's certificate authority "
                "doesn't pass. Set strict_x509: false under tak: in config.yaml.")
    if "verify failed" in t and "mismatch" in t:
        return ("The TAK Server's certificate doesn't name the address the bridge uses. Type the address its "
                "certificate was made for on the TAK screen.")
    if "verify failed" in t and "expired" in t:
        return "The TAK Server's own certificate has expired. Its admin has to renew it."
    if "verify failed" in t:
        return ("The TAK Server's certificate isn't from the certificate authority loaded on the TAK screen. Load the "
                "TAK Server's truststore there.")
    if "key values mismatch" in t:
        return "The key file doesn't belong to the certificate. Load the certificate again on the TAK screen."
    if "pem lib" in t or "bad decrypt" in t:
        return ("The key of the bridge's certificate couldn't be opened. If it has a password, check the one saved "
                "for it, or load the certificate again on the TAK screen.")
    if "alert" in t and ("certificate" in t or "unknown ca" in t or "access denied" in t or "handshake failure" in t):
        return TURNED_DOWN
    if quick and isinstance(e, (ConnectionResetError, ConnectionAbortedError, ssl.SSLEOFError, ssl.SSLZeroReturnError)):
        return TURNED_DOWN
    if quick and "server closed the connection" in t:
        return TURNED_DOWN
    if isinstance(e, ConnectionRefusedError):
        return "Nothing answered on that port. Check the TAK Server address and port, and that TAK Server is running."
    if isinstance(e, socket.gaierror):
        return "That TAK Server name can't be found. Check the address on the TAK screen."
    if isinstance(e, TimeoutError):
        return "No answer from TAK Server. Check the address, the port, and any firewall in between."
    return ""


def describe_error(e: BaseException, quick: bool = False) -> str:
    """The error, then what to do about it."""
    text = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
    hint = explain(e, quick)
    return f"{text}. {hint}" if hint else text


PROBE_SECONDS = 3


async def probe(tak_cfg: dict, group_cfg: dict, password: str | None = None) -> str:
    """Connect once with one connection's certificate and wait a moment, sending nothing. "" when TAK Server
    kept the connection open, otherwise what went wrong. With TLS 1.3 the sign-in looks finished before TAK
    Server has checked the bridge's certificate, so a refusal only shows a moment later."""
    if not str(tak_cfg.get("host") or "").strip():
        # Windows takes an empty name to mean this computer, so don't try.
        return "There's no TAK Server address yet. Type it on the setup page's TAK screen (host: under tak: in config.yaml)."
    writer = None
    signed_in = False
    try:
        ctx = make_ssl_context(tak_cfg, group_cfg, password)
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(tak_cfg["host"], int(tak_cfg["port"]), ssl=ctx,
                                    server_hostname=tak_cfg["host"] if ctx.check_hostname else None), 15)
        signed_in = True
        try:
            data = await asyncio.wait_for(reader.read(1), PROBE_SECONDS)
        except asyncio.TimeoutError:
            return ""                         # still open and quiet: TAK Server took the certificate
        if not data:
            raise ConnectionError("server closed the connection")
        return ""
    except asyncio.TimeoutError:
        return describe_error(TimeoutError("no answer within 15 seconds"))
    except (OSError, ValueError) as e:          # ssl errors are OSErrors too
        return describe_error(e, quick=signed_in or isinstance(e, (ConnectionResetError, ssl.SSLError)))
    finally:
        if writer is not None:
            writer.close()


PING_SECONDS = 60
STEADY_SECONDS = 60     # a connection must stay up this long before earlier failures are forgotten
# Waiting to be sent, by size as well as by count: one long track can be hundreds of kilobytes, and while TAK
# Server can't be reached 10,000 of them would fill the memory. What is dropped is sent again on reconnecting.
MAX_QUEUED = 64 * 1024 * 1024
WRITE_SECONDS = 30      # TAK Server must take what the bridge writes within this time
MAX_TYPES = 100         # kinds of message counted for the setup page


def _keep_alive(writer: asyncio.StreamWriter) -> None:
    """Notice a dead link (cable pulled, VPN dropped) in about two minutes instead of a quarter of an hour."""
    import socket
    sock = writer.get_extra_info("socket")
    if sock is None:
        return
    opts = [(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)]
    for name, value in (("TCP_KEEPIDLE", 60), ("TCP_KEEPINTVL", 15), ("TCP_KEEPCNT", 4), ("TCP_USER_TIMEOUT", 90_000)):
        if hasattr(socket, name):
            opts.append((socket.IPPROTO_TCP, getattr(socket, name), value))
    for level, opt, value in opts:
        try:
            sock.setsockopt(level, opt, value)
        except OSError:
            pass


def ping(uid: str) -> str:
    from .cot import iso, now, quoteattr
    t = now()
    return (f'<event version="2.0" uid={quoteattr(uid + "-ping")} type="t-x-c-t" how="h-g-i-g-o" time="{iso(t)}" start="{iso(t)}" '
            f'stale="{iso(t + timedelta(seconds=20))}"><point lat="0.0" lon="0.0" hae="0.0" ce="9999999.0" '
            'le="9999999.0"/><detail/></event>')


class TakConnection:
    """Keeps one connection up, sends queued CoT, and passes anything the server sends back to on_message."""

    def __init__(self, group: str, cfg: dict, on_give_up, password: str | None = None):
        self.group = group
        self.tak = cfg["tak"]
        self.gcfg = cfg["tak"]["channels"][group]
        self.debug = cfg["logging"].get("cot_debug", False)
        b = cfg["backoff"]
        self.backoff = Backoff(f"tak:{group}", b["steps_seconds"], b["max_consecutive_failures"])
        self.queue: asyncio.Queue[str] = asyncio.Queue(maxsize=10000)
        self.queued = 0         # characters waiting in the queue (see MAX_QUEUED)
        self.connected = asyncio.Event()
        self.on_give_up = on_give_up
        self.password = password
        self.sent = 0
        self._task: asyncio.Task | None = None
        self.on_connect = None  # callback: resend current picture after a reconnect
        self.on_message = None  # callback(group, xml): CoT that TAK Server sends to the bridge (chat, positions)
        self.received = 0
        self.types: Counter = Counter()   # what TAK Server has sent, by CoT type (shown on the setup page)
        self.ping_uid = f"caltopo-tak-bridge-{group}"
        self.dropped = 0        # messages dropped because the send queue was full
        self.carry: str | None = None   # taken off the queue just as the connection dropped: sent first next time
        self.error = ""                 # why the last try failed, in plain words (shown on the setup page)

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name=f"tak-{self.group}")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass

    def send(self, xml: str) -> None:
        try:
            if self.queued + len(xml) > MAX_QUEUED:
                raise asyncio.QueueFull
            self.queue.put_nowait(xml)
            self.queued += len(xml)
        except asyncio.QueueFull:
            if not self.dropped:      # say it once, not for every message, while TAK Server can't be reached
                log.error("[%s] %d messages are waiting for TAK Server; newer ones are dropped until it is back",
                          self.group, self.queue.qsize())
            self.dropped += 1

    async def _drain(self, reader: asyncio.StreamReader) -> None:
        from .cot import StreamSplitter
        split = StreamSplitter()
        while True:
            data = await reader.read(65536)
            if not data:
                raise ConnectionError("server closed the connection")
            if self.on_message is None:
                continue
            for xml in split.feed(data):
                self.received += 1
                i = xml.find('type="')
                if i >= 0:
                    kind = xml[i + 6:xml.find('"', i + 6)][:20]
                    if kind in self.types or len(self.types) < MAX_TYPES:   # a device sending made-up types can't fill memory
                        self.types[kind] += 1
                try:
                    self.on_message(self.group, xml)
                except Exception:  # noqa: BLE001
                    log.exception("[%s] handling an incoming message failed", self.group)

    async def _run(self) -> None:
        while True:
            writer = None
            up_since = 0.0
            try:
                ctx = make_ssl_context(self.tak, self.gcfg, self.password)
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(self.tak["host"], int(self.tak["port"]), ssl=ctx,
                                            server_hostname=self.tak["host"] if ctx.check_hostname else None),
                    timeout=20,
                )
                log.info("[%s] connected to %s:%s", self.group, self.tak["host"], self.tak["port"])
                _keep_alive(writer)
                up_since = time.monotonic()
                self.connected.set()
                if self.dropped:
                    log.warning("[%s] %d messages were dropped while TAK Server couldn't be reached; "
                                "the whole picture is sent again now", self.group, self.dropped)
                    self.dropped = 0
                if self.on_connect:
                    self.on_connect(self.group)
                drain = asyncio.create_task(self._drain(reader))
                # A TAK client says hello with a ping (t-x-c-t) and keeps doing so. It shows nothing on any map.
                writer.write(ping(self.ping_uid).encode("utf-8") + b"\n")
                await self._flush(writer)
                last_ping = time.monotonic()
                get: asyncio.Task | None = None
                try:
                    while True:
                        if self.backoff.failures and time.monotonic() - up_since >= STEADY_SECONDS:
                            self.backoff.ok()       # up long enough: the earlier failures are behind us
                        if self.error and time.monotonic() - up_since >= 10:
                            self.error = ""
                        if time.monotonic() - last_ping > PING_SECONDS:
                            writer.write(ping(self.ping_uid).encode("utf-8") + b"\n")
                            await self._flush(writer)
                            last_ping = time.monotonic()
                        if self.carry is not None:
                            xml, self.carry = self.carry, None
                        else:
                            get = asyncio.create_task(self.queue.get())
                            done, _ = await asyncio.wait({get, drain}, timeout=PING_SECONDS,
                                                         return_when=asyncio.FIRST_COMPLETED)
                            if get not in done:
                                get.cancel()
                                if drain in done:
                                    drain.result()
                                continue
                            xml = get.result()
                            self.queued -= len(xml)
                            if drain in done:
                                # The connection dropped just as this message came off the queue. Keep it for
                                # the next connection: it may be a delete, which resending the picture doesn't cover.
                                self.carry = xml
                                drain.result()
                        try:
                            writer.write(xml.encode("utf-8") + b"\n")
                            await self._flush(writer)
                        except Exception:
                            self.carry = xml        # may not have arrived: send it again once connected
                            raise
                        self.sent += 1
                        if self.debug:
                            log.debug("[%s] sent %s", self.group, xml)
                finally:
                    if get is not None and not get.done():
                        get.cancel()        # on Stop or Restart too, or the log says a task was destroyed while pending
                    drain.cancel()
                    if drain.done() and not drain.cancelled():
                        drain.exception()     # already reported through drain.result(); keeps the log quiet
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                self.connected.clear()
                # A server that takes the connection and drops it straight away counts as a failure, so
                # the waits grow (5 s, 15 s, 1 min, 5 min) instead of reconnecting every 5 seconds forever.
                if up_since and time.monotonic() - up_since >= STEADY_SECONDS:
                    self.backoff.ok()
                # Turned away while signing in, or straight after (TLS 1.3): most often the certificate.
                quick = (time.monotonic() - up_since < 10) if up_since else isinstance(e, (ConnectionResetError, ssl.SSLError))
                self.error = describe_error(e, quick)
                try:
                    await self.backoff.fail(self.error)
                except GiveUp as g:
                    await self.on_give_up(str(g))
                    return
            finally:
                if writer is not None:
                    writer.close()

    async def _flush(self, writer: asyncio.StreamWriter) -> None:
        try:
            await asyncio.wait_for(writer.drain(), timeout=WRITE_SECONDS)
        except asyncio.TimeoutError:
            raise ConnectionError(f"TAK Server stopped taking data for {WRITE_SECONDS} seconds") from None
