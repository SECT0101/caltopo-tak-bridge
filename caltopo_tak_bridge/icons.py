"""Choosing a TAK icon for a CalTopo marker.

The tables in icons.json come from the Node-RED caltopo-streamer flow, so markers look the same
as they did there. The order of choice:

  1. the CalTopo symbol's own match ("symbols"), unless the symbol is a plain shape (a dot, pin,
     square...) or one where the title says more ("title_first"); then the title is checked first
  2. the older extra symbol table ("extra_symbols")
  3. keyword rules run against the symbol name and title ("rules")
  4. a plain placemark, so nothing ever shows without an icon

A plain dot with no title match comes back as no icon at all: it is sent as a colored spot in
the marker's own CalTopo color, which is how CalTopo shows it.

With the CalTopo icon set turned on (tak.caltopo_icons), a marker whose symbol is in that set gets
CalTopo's own picture instead, so it looks the same in TAK as on the map. A plain shape (a dot,
pin, square...) is checked against the keyword rules first, as before, and otherwise gets the set's
copy in the nearest of its 12 colors. Symbols the set doesn't have still go through the tables above.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

ICONS_FILE = Path(__file__).with_name("icons.json")
# Only the start of a marker's title and description is checked for keywords. A long description
# (anyone who can edit the map can paste one) would otherwise take seconds to check on every map read.
MAX_TEXT = 600


@lru_cache(maxsize=1)
def tables() -> dict:
    d = json.loads(ICONS_FILE.read_text(encoding="utf-8"))
    d["_rules"] = [(re.compile(r["pattern"], re.I), d["icons"][r["icon"]]) for r in d["rules"]]
    d["_symbols"] = {k.lower(): v for k, v in d["symbols"].items()}
    d["_extra"] = {k.lower(): v for k, v in d["extra_symbols"].items()}
    return d


def _rule(text: str) -> str | None:
    for rx, path in tables()["_rules"]:
        if rx.search(text):
            return path
    return None


def resolve(symbol: str | None, title: str = "", live: bool = False, caltopo_set: bool = False,
            color: str | None = None) -> str | None:
    """The iconset path for a marker, or None for a plain colored spot.

    caltopo_set: use the CalTopo icon set where it has the symbol. color: the marker's CalTopo
    color as RRGGBB, which picks the colored copy of a plain shape."""
    key = str(symbol or "").strip().lower()[:100]
    title = str(title or "")[:MAX_TEXT]
    if caltopo_set and not live:
        path = _from_set(key, _palette_name(color), title)
        if path:
            return path
    return _resolve(key, title, bool(live))


@lru_cache(maxsize=1)
def caltopo_set() -> dict:
    """The CalTopo icon set: uid, group, its symbols by lowercase name, and its plain shapes."""
    t = tables()
    s = t["caltopo_set"]
    return {"uid": s["uid"], "group": s["group"], "shapes": frozenset(s["shapes"]),
            "symbols": {n.lower(): n for n in s["symbols"]}, "palette": t["palette"]}


@lru_cache(maxsize=512)
def _palette_name(color: str | None) -> str | None:
    """The nearest of the set's 12 colors to an RRGGBB color, or None when there is no usable color."""
    c = str(color or "").strip().lstrip("#")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", c):
        return None
    r, g, b = int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
    best, gap = None, None
    for name, (pr, pg, pb) in caltopo_set()["palette"].items():
        d = (pr - r) ** 2 + (pg - g) ** 2 + (pb - b) ** 2
        if gap is None or d < gap:
            best, gap = name, d
    return best


@lru_cache(maxsize=4096)
def _from_set(key: str, color: str | None, title: str) -> str | None:
    # As the Node-RED flow's CalTopo iconset choice: a plain shape says nothing by itself, so a
    # keyword in the title ("road closed", "helispot"...) wins first; otherwise the shape in its color.
    s = caltopo_set()
    name = s["symbols"].get(key)
    if not name:
        return None
    if name in s["shapes"]:
        rule = _rule(title)
        if rule:
            return rule
        if color:
            name = f"{name}-{color}"
    return f"{s['uid']}/{s['group']}/{name}.png"


@lru_cache(maxsize=8192)
def _resolve(key: str, title: str, live: bool) -> str | None:
    # Kept: a map is read every few seconds and its markers rarely change, so each one is worked out once.
    t = tables()
    native = t["_symbols"].get(key)
    path = None
    if native:
        if native == "@" or key in t["title_first"]:
            if not live:
                path = _rule(title)
                if not path and native == "@":
                    return None
                path = path or native
        else:
            path = native
    if not path:
        path = t["_extra"].get(key)
    if not path and not live:
        path = _rule(f"{key} {title}")
    if not path and key in ("", "point") and not live:
        return None
    return path or t["icons"]["fallback"]


def clue_icon() -> str:
    return tables()["icons"]["clue"]


# --- the other way: a TAK icon to a CalTopo symbol ------------------------------------------------

AFFILIATION_COLORS = {"h": "FF0000", "s": "FF0000", "j": "FF0000", "k": "FF0000",   # hostile, suspect
                      "f": "0000FF", "a": "0000FF", "n": "00C000", "u": "FFFF00", "p": "FFFF00"}
COT_TYPE_SYMBOLS = {"b-m-p-c": "airops-checkpoint", "b-m-p-s-p-i": "flag-1", "b-m-p-s-p-loc": "point"}


@lru_cache(maxsize=1)
def _reverse() -> tuple[dict, dict]:
    """iconset path -> CalTopo symbol, by full path and by "group/file" (the iconset uid can differ)."""
    t = tables()
    full: dict[str, str] = {}
    short: dict[str, str] = {}
    for table in (t["symbols"], t["extra_symbols"]):
        for sym, path in table.items():
            if path == "@" or not path:
                continue
            full.setdefault(path.lower(), sym)
            short.setdefault("/".join(path.lower().split("/")[-2:]), sym)
    return full, short


def _set_marker(iconsetpath: str) -> tuple[str, str | None] | None:
    """A TAK icon from the CalTopo icon set back to its CalTopo symbol (and color, for a colored shape)."""
    s = caltopo_set()
    parts = [x for x in re.split(r"[/:]", iconsetpath.strip().lower()) if x]
    if len(parts) < 2 or (parts[0] != s["uid"] and parts[-2] != s["group"].lower()):
        return None
    stem = re.sub(r"\.png$", "", parts[-1])
    if stem in s["symbols"]:
        return s["symbols"][stem], None
    shape, _, color = stem.rpartition("-")
    name = s["symbols"].get(shape)
    if name in s["shapes"] and color in s["palette"]:
        return name, "%02X%02X%02X" % tuple(s["palette"][color])
    return None


def caltopo_marker(iconsetpath: str | None, cot_type: str = "") -> tuple[str, str | None]:
    """The CalTopo marker-symbol for a TAK marker, and a color (RRGGBB) when the icon implies one."""
    p = str(iconsetpath or "").strip()
    if p:
        from_set = _set_marker(p)
        if from_set:
            return from_set
        full, short = _reverse()
        low = p.lower()
        sym = full.get(low) or short.get("/".join(low.split("/")[-2:]))
        if sym:
            return sym, None
        name = low.rsplit("/", 1)[-1]
        m = re.match(r"(red|ylw|grn|ltblu|blue|purple|pink|wht)-pushpin", name)
        if m:   # Google pushpins: CalTopo has no pushpin, so a dot in the pin's color
            colors = {"red": "FF0000", "ylw": "FFFF00", "grn": "00C000", "ltblu": "00FFFF", "blue": "0000FF",
                      "purple": "8000FF", "pink": "FF00FF", "wht": "FFFFFF"}
            return "point", colors[m.group(1)]
    for prefix, sym in COT_TYPE_SYMBOLS.items():
        if cot_type.startswith(prefix):
            return sym, None
    parts = cot_type.split("-")
    if len(parts) > 1 and parts[0] == "a":     # a military symbol (2525): a dot in its affiliation color
        return "point", AFFILIATION_COLORS.get(parts[1])
    return "point", None
