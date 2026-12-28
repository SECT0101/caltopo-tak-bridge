"""The CalTopo icon set, handed out from the setup page.

Three ways to get it onto TAK devices:
  - download it: the icon set itself (CloudTAK: Iconsets > Zip Upload; ATAK: Import), or a data package
    that holds it (ATAK imports the icon set inside)
  - push the data package to TAK Server, where it shows under Data Packages for the connection's groups
  - send it to one TAK user: it's pushed to TAK Server first, then the user's ATAK is told to fetch it
    (a file transfer request, the same message CloudTAK sends when it shares a data package)

The data package is built the same way every time, so its sha256 doesn't change. Before pushing it to
TAK Server the page asks TAK Server whether it already has that file (Marti/sync/missionquery, the check
ATAK makes too), so pressing the button twice doesn't make a second copy.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import re
import ssl
import time
import uuid
import zipfile
from pathlib import Path
from urllib.parse import quote
from xml.sax.saxutils import quoteattr

import aiohttp

from caltopo_tak_bridge import icons
from caltopo_tak_bridge.tak import describe_error, make_ssl_context

ICONSET_ZIP = Path(icons.__file__).with_name("iconsets") / "caltopo-iconset.zip"
ICONSET_NAME = "CalTopo-iconset.zip"
PACKAGE_NAME = "CalTopo-icons.zip"
PACKAGE_TITLE = "CalTopo icons"
PACKAGE_UID = str(uuid.uuid5(uuid.NAMESPACE_URL, "caltopo-tak-bridge/caltopo-icons"))
SENDER_UID = "CalTopo-Bridge-setup-page"
STAMP = (2026, 1, 1, 0, 0, 0)
UPLOAD_SECONDS = 60
# A callsign as typed on the page: letters, digits, spaces and the usual punctuation, nothing that could
# break out of the XML (it's escaped anyway) or hide in the log.
CALLSIGN = re.compile(r"[\w .,()\-#/@+]{1,64}")


class IconPackError(RuntimeError):
    pass


def available() -> bool:
    return ICONSET_ZIP.is_file()


def iconset_bytes() -> bytes:
    try:
        return ICONSET_ZIP.read_bytes()
    except OSError as e:
        raise IconPackError(f"the CalTopo icon set isn't in this copy of the bridge ({ICONSET_ZIP.name}: {e.strerror})")


def package_bytes() -> bytes:
    """A TAK data package (version 2 manifest) holding the icon set zip."""
    manifest = ('<MissionPackageManifest version="2"><Configuration>'
                f'<Parameter name="uid" value={quoteattr(PACKAGE_UID)}/>'
                f'<Parameter name="name" value={quoteattr(PACKAGE_TITLE)}/>'
                '<Parameter name="onReceiveDelete" value="true"/></Configuration><Contents>'
                f'<Content ignore="false" zipEntry={quoteattr(ICONSET_NAME)}/></Contents></MissionPackageManifest>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(zipfile.ZipInfo("MANIFEST/manifest.xml", STAMP), manifest, zipfile.ZIP_DEFLATED)
        # Already compressed: stored as it is.
        z.writestr(zipfile.ZipInfo(ICONSET_NAME, STAMP), iconset_bytes(), zipfile.ZIP_STORED)
    return buf.getvalue()


def web_base(tak_cfg: dict) -> str:
    return f"https://{tak_cfg['host']}:{int(tak_cfg.get('api_port') or 8443)}"


def _ssl(tak_cfg: dict, ch: dict, password: str | None) -> ssl.SSLContext:
    if not str(tak_cfg.get("host") or "").strip():
        raise IconPackError("there's no TAK Server address yet (TAK screen)")
    if not str(ch.get("cert_file") or "").strip():
        raise IconPackError("that connection has no certificate yet (TAK screen)")
    try:
        return make_ssl_context(tak_cfg, ch, password)
    except (OSError, ValueError) as e:
        raise IconPackError(describe_error(e)) from None


async def upload(tak_cfg: dict, ch: dict, password: str | None) -> tuple[str, int, bool]:
    """Push the data package to TAK Server (Data Packages) with this connection's certificate, unless TAK Server
    already has it. Returns its sha256 and size, which is how TAK Server and TAK devices name the file, and
    whether it was there already."""
    data = package_bytes()
    sha = hashlib.sha256(data).hexdigest()
    ctx = _ssl(tak_cfg, ch, password)
    base = web_base(tak_cfg)
    url = base + "/Marti/sync/missionquery"
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=UPLOAD_SECONDS)) as s:
            # 200: TAK Server has a file with this sha256 for the certificate's groups. 404: it doesn't.
            async with s.get(url, params={"hash": sha}, ssl=ctx, allow_redirects=False) as r:
                body = (await r.content.read(2000)).decode("utf-8", "replace")
                if r.status == 200:
                    return sha, len(data), True
                if r.status != 404:
                    raise IconPackError(f"TAK Server answered {r.status} {_short(body)}")
            form = aiohttp.FormData()
            form.add_field("assetfile", data, filename=PACKAGE_NAME, content_type="application/x-zip-compressed")
            url = base + "/Marti/sync/missionupload"
            params = {"hash": sha, "filename": PACKAGE_NAME, "creatorUid": SENDER_UID}
            async with s.post(url, params=params, data=form, ssl=ctx, allow_redirects=False) as r:
                body = (await r.content.read(2000)).decode("utf-8", "replace")
                if r.status != 200:
                    raise IconPackError(f"TAK Server answered {r.status} {_short(body)}")
    except asyncio.TimeoutError:
        raise IconPackError(f"no answer from {url.split('?')[0]} within {UPLOAD_SECONDS} seconds") from None
    except (aiohttp.ClientError, OSError, ValueError) as e:     # ssl errors are OSErrors too
        raise IconPackError(describe_error(e)) from None
    return sha, len(data), False


def _short(text: str) -> str:
    text = re.sub(r"<[^>]*>", " ", text)
    text = " ".join(text.split())
    return text[:160]


def transfer_cot(tak_cfg: dict, callsign: str, sha: str, size: int) -> bytes:
    """The file transfer request CloudTAK sends when it shares a data package, addressed to one callsign."""
    now = time.time()
    t = lambda s: time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(s))   # noqa: E731
    url = f"{web_base(tak_cfg)}/Marti/sync/content?hash={quote(sha)}"
    return (f'<event version="2.0" uid={quoteattr(str(uuid.uuid4()))} type="b-f-t-r" how="h-e" time="{t(now)}" '
            f'start="{t(now)}" stale="{t(now + 600)}"><point lat="0" lon="0" hae="0" ce="9999999" le="9999999"/>'
            f'<detail><fileshare filename={quoteattr(PACKAGE_NAME)} senderUrl={quoteattr(url)} '
            f'sizeInBytes="{int(size)}" sha256={quoteattr(sha)} senderUid={quoteattr(SENDER_UID)} '
            f'senderCallsign="CalTopo Bridge" name={quoteattr(PACKAGE_TITLE)}/>'
            f'<marti><dest callsign={quoteattr(callsign)}/></marti></detail></event>').encode("utf-8")


async def send(tak_cfg: dict, ch: dict, password: str | None, callsign: str) -> None:
    """Push the data package to TAK Server, then ask one TAK user's device to fetch it."""
    callsign = callsign.strip()
    if not CALLSIGN.fullmatch(callsign):
        raise IconPackError("type the TAK user's callsign as it shows in TAK")
    sha, size, _ = await upload(tak_cfg, ch, password)
    ctx = _ssl(tak_cfg, ch, password)
    writer = None
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(tak_cfg["host"], int(tak_cfg["port"]), ssl=ctx,
                                    server_hostname=tak_cfg["host"] if ctx.check_hostname else None), 15)
        writer.write(transfer_cot(tak_cfg, callsign, sha, size))
        await asyncio.wait_for(writer.drain(), 15)
        await asyncio.sleep(1)          # let TAK Server read it before the connection closes
    except asyncio.TimeoutError:
        raise IconPackError("no answer from TAK Server within 15 seconds") from None
    except (OSError, ValueError) as e:
        raise IconPackError(describe_error(e)) from None
    finally:
        if writer is not None:
            writer.close()


def count() -> int:
    """How many icons the set holds (0 when it's missing or broken)."""
    try:
        with zipfile.ZipFile(io.BytesIO(iconset_bytes())) as z:
            return sum(1 for i in z.namelist() if i.lower().endswith(".png"))
    except (IconPackError, zipfile.BadZipFile):
        return 0
