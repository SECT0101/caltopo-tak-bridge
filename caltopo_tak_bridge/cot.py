"""Building CoT messages for TAK."""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta, timezone
from xml.sax.saxutils import escape as _escape
from xml.sax.saxutils import quoteattr as _quoteattr

UNKNOWN = 9999999.0
SOURCE_TAG = "_caltopo_"
# What the bridge itself sends to TAK: CalTopo items, its announce contact and its pings. When TAK
# echoes them back they are not TAK users or TAK drawings.
OWN_UID_PREFIXES = ("CalTopo-", "caltopo-tak-bridge")
# Taken out of names from TAK (callsigns, senders) before they reach the log or the setup page: control
# characters, Unicode line and paragraph breaks (U+0085, U+2028, U+2029, which could split one log line into a
# made-up second one) and text-direction marks and overrides (which can make a name read as something else).
NAME_CONTROL = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029\u200e\u200f\u202a-\u202e\u2066-\u2069\u061c]")


# Characters XML 1.0 can't hold at all, even escaped. One of them in a CalTopo title would make the
# whole message unreadable to TAK Server, so they are taken out.
_BAD_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff\ud800-\udfff]")


def clean(text) -> str:
    return _BAD_XML.sub("", str(text))


MAX_NAME = 200          # characters in a name (callsign) sent to TAK
MAX_REMARKS = 8000      # characters in remarks: a CalTopo description can be any length


def cap(text, most: int) -> str:
    t = str(text or "")
    return t if len(t) <= most else t[:most - 1] + "\u2026"


def escape(text) -> str:
    return _escape(clean(text))


def quoteattr(text) -> str:
    return _quoteattr(clean(text))


_DECLARATIONS = re.compile(r"<!\s*(DOCTYPE|ENTITY|ELEMENT|ATTLIST)", re.I)


def parse(xml: str):
    """Read one CoT message that came from TAK Server. A message with a document type or entity
    declaration (the way into "billion laughs" and outside-file tricks) is refused before it is parsed.
    Returns an ElementTree element, or None when the message isn't usable XML."""
    import xml.etree.ElementTree as ET  # noqa: S405 - declarations are refused first, see above
    if not xml or _DECLARATIONS.search(xml):
        return None
    try:
        return ET.fromstring(xml)  # noqa: S314
    except ET.ParseError:
        return None


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def now() -> datetime:
    return datetime.now(timezone.utc)


def to_signed(v: int) -> int:
    v &= 0xFFFFFFFF
    return v - (1 << 32) if v & 0x80000000 else v


def css_to_argb(css: str | None, opacity: float | None = 1.0, default: str = "#FF0000") -> int:
    """'#RRGGBB' plus an opacity from 0 to 1 -> TAK's signed ARGB number."""
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", str(css or "").strip()) or re.fullmatch(r"#?([0-9a-fA-F]{6})", default)
    try:
        a = 1.0 if opacity is None else max(0.0, min(1.0, float(opacity)))
    except (TypeError, ValueError):
        a = 1.0
    return to_signed((round(255 * a) << 24) | int(m.group(1), 16))


def _event(uid: str, cot_type: str, lat: float, lon: float, detail: str, stale_seconds: int, how: str = "h-g-i-g-o") -> str:
    t = now()
    return (
        f'<event version="2.0" uid={quoteattr(uid)} type={quoteattr(cot_type)} how={quoteattr(how)} '
        f'time="{iso(t)}" start="{iso(t)}" stale="{iso(t + timedelta(seconds=stale_seconds))}">'
        f'<point lat="{lat:.7f}" lon="{lon:.7f}" hae="{UNKNOWN:.1f}" ce="{UNKNOWN:.1f}" le="{UNKNOWN:.1f}"/>'
        f"<detail>{detail}</detail></event>"
    )


def _source(map_id: str, feature_id: str) -> str:
    return f"<{SOURCE_TAG} map={quoteattr(map_id)} id={quoteattr(feature_id)}/>"


def point(*, uid: str, cot_type: str, lat: float, lon: float, callsign: str, remarks: str = "",
          argb: int | None = None, iconsetpath: str | None = None, stale_seconds: int,
          map_id: str = "", feature_id: str = "", phone: str = "", team: str = "", how: str = "h-g-i-g-o") -> str:
    """team: a TAK team color (Cyan, Blue, Green...). TAK then draws the point as a round team dot,
    the way it shows other TAK users, instead of a military symbol."""
    callsign, remarks = cap(callsign, MAX_NAME), cap(remarks, MAX_REMARKS)
    d = [f"<contact callsign={quoteattr(callsign)}" + (f" phone={quoteattr(phone)}" if phone else "") + "/>"]
    if team:
        d.append(f'<__group name={quoteattr(team)} role="Team Member"/>')
    if argb is not None:
        d.append(f'<color argb="{argb}" value="{argb}"/>')
    if iconsetpath:
        d.append(f"<usericon iconsetpath={quoteattr(iconsetpath)}/>")
    if remarks:
        d.append(f"<remarks>{escape(remarks)}</remarks>")
    d.append(_source(map_id, feature_id))
    return _event(uid, cot_type, lat, lon, "".join(d), stale_seconds, how)


def shape(*, uid: str, points: list[tuple[float, float]], closed: bool, callsign: str, remarks: str = "",
          stroke: int, weight: float = 3.0, fill: int | None = None, labels: bool = False,
          stale_seconds: int, map_id: str = "", feature_id: str = "") -> str:
    """A drawn line or area (u-d-f). points are (lat, lon)."""
    pts = list(points)
    callsign, remarks = cap(callsign, MAX_NAME), cap(remarks, MAX_REMARKS)
    if closed and pts and pts[0] != pts[-1]:
        pts.append(pts[0])
    d = [f"<contact callsign={quoteattr(callsign)}/>"]
    d += [f'<link point="{la:.7f},{lo:.7f}"/>' for la, lo in pts]
    d.append(f'<strokeColor value="{stroke}"/><strokeWeight value="{weight:.1f}"/>')
    if closed and fill is not None:
        d.append(f'<fillColor value="{fill}"/>')
    d.append(f'<labels_on value="{"true" if labels else "false"}"/>')
    if remarks:
        d.append(f"<remarks>{escape(remarks)}</remarks>")
    d.append(_source(map_id, feature_id))
    la0, lo0 = pts[0]
    return _event(uid, "u-d-f", la0, lo0, "".join(d), stale_seconds)


def delete(uid: str) -> str:
    t = now()
    return (
        f'<event version="2.0" uid={quoteattr(uid + "-delete-" + uuid.uuid4().hex[:8])} type="t-x-d-d" how="h-g-i-g-o" '
        f'time="{iso(t)}" start="{iso(t)}" stale="{iso(t + timedelta(seconds=60))}">'
        f'<point lat="0" lon="0" hae="{UNKNOWN:.1f}" ce="{UNKNOWN:.1f}" le="{UNKNOWN:.1f}"/>'
        f'<detail><link uid={quoteattr(uid)} relation="none" type="none"/><__forcedelete/></detail></event>'
    )


_TIMES = re.compile(r' (time|start|stale)="[^"]*"')


def fingerprint(xml: str) -> str:
    """The message without its times, to tell whether anything on the map really changed."""
    return _TIMES.sub("", xml)


class StreamSplitter:
    """TAK Server sends CoT back to back with no separator. This cuts the byte stream into <event> messages."""

    def __init__(self, max_bytes: int = 2_000_000):
        self.buf = b""
        self.max = max_bytes
        self.searched = 0     # how far the waiting part has already been searched for its end

    def feed(self, data: bytes) -> list[str]:
        self.buf += data
        out = []
        while True:
            start = self.buf.find(b"<event")
            if start < 0:
                self.buf = self.buf[-6:]   # keep a possible partial "<event" tag
                self.searched = 0
                break
            if start > 0:
                self.buf = self.buf[start:]
                self.searched = 0
            # Search only the new part for the end, so a large message that arrives in many small
            # pieces isn't searched from the start again for every piece.
            end = self.buf.find(b"</event>", self.searched)
            if end < 0:
                # a self-closing <event .../> is not valid CoT; just wait for more data
                self.searched = max(0, len(self.buf) - 7)
                if len(self.buf) > self.max:
                    self.buf = b""          # garbage or an oversized message: drop it
                    self.searched = 0
                break
            end += len(b"</event>")
            out.append(self.buf[:end].decode("utf-8", "replace"))
            self.buf = self.buf[end:]
            self.searched = 0
        return out
