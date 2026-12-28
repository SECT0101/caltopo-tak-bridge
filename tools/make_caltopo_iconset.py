"""Build the bridge's CalTopo icon set (caltopo_tak_bridge/iconsets/caltopo-iconset.zip).

Input: the CalTopo icon set as CloudTAK downloads it (Iconsets > CalTopo > download > TAK Compatible).
CloudTAK writes each icon's name with its folder in front (name="CalTopo/aed.png"). ATAK looks icons
up by the file name alone, so this writes the list again with bare names (name="aed.png") and the
pictures in the CalTopo folder, the way icon sets made in ATAK are laid out. CloudTAK reads that
layout too.

It checks that the set holds exactly the 572 icons icons.json names (CalTopo's 380 symbols, plus each
plain shape in the 12 palette colors) and that every one is a real PNG picture of a sensible size.
The zip is written the same way every time, so the same pictures always give the same file.

    python tools/make_caltopo_iconset.py <downloaded zip> [output zip]
"""
from __future__ import annotations

import json
import struct
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import quoteattr

ROOT = Path(__file__).resolve().parent.parent
ICONS = ROOT / "caltopo_tak_bridge" / "icons.json"
OUT = ROOT / "caltopo_tak_bridge" / "iconsets" / "caltopo-iconset.zip"
MAX_ICON = 256 * 1024        # bytes; CalTopo's pictures are a few kilobytes
MAX_SIDE = 512               # pixels
STAMP = (2026, 1, 1, 0, 0, 0)


def expected() -> tuple[str, str, list[str]]:
    t = json.loads(ICONS.read_text(encoding="utf-8"))
    s = t["caltopo_set"]
    names = list(s["symbols"]) + [f"{shape}-{color}" for shape in s["shapes"] for color in t["palette"]]
    return s["uid"], s["group"], names


def png_size(data: bytes) -> tuple[int, int]:
    if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        raise ValueError("not a PNG picture")
    return struct.unpack(">II", data[16:24])


def build(src: Path, out: Path = OUT) -> int:
    uid, group, names = expected()
    with zipfile.ZipFile(src) as z:
        xml_names = [n for n in z.namelist() if n.lower().rsplit("/", 1)[-1] == "iconset.xml"]
        if len(xml_names) != 1:
            raise SystemExit(f"{src}: expected one iconset.xml, found {len(xml_names)}")
        info = z.getinfo(xml_names[0])
        if info.file_size > 1024 * 1024:
            raise SystemExit("iconset.xml is far too big for an icon list")
        root = ET.fromstring(z.read(info))
        if root.tag != "iconset" or root.get("uid") != uid:
            raise SystemExit(f"{src}: this isn't the CalTopo icon set (uid {root.get('uid')!r}, expected {uid})")
        pictures = {}
        for n in z.namelist():
            if n.endswith("/") or n == xml_names[0]:
                continue
            parts = n.split("/")
            if len(parts) != 2 or parts[0] != group or not parts[1].lower().endswith(".png"):
                raise SystemExit(f"{src}: unexpected file {n!r}")
            i = z.getinfo(n)
            if i.file_size > MAX_ICON:
                raise SystemExit(f"{n} is {i.file_size} bytes, too big for an icon")
            data = z.read(n)
            w, hgt = png_size(data)
            if not (1 <= w <= MAX_SIDE and 1 <= hgt <= MAX_SIDE):
                raise SystemExit(f"{n} is {w}x{hgt} pixels")
            pictures[parts[1][:-4]] = data
    missing = sorted(set(names) - set(pictures))
    extra = sorted(set(pictures) - set(names))
    if missing or extra:
        raise SystemExit(f"icons don't match icons.json: missing {missing[:10]}, extra {extra[:10]}")
    lines = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
             f'<iconset version="1" name={quoteattr(root.get("name") or group)} defaultGroup={quoteattr(group)} '
             f'skipResize="false" uid={quoteattr(uid)}>']
    lines += [f'  <icon name={quoteattr(n + ".png")} type2525b="a-f-G"/>' for n in names]
    lines.append("</iconset>")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        z.writestr(zipfile.ZipInfo("iconset.xml", STAMP), "\n".join(lines) + "\n", zipfile.ZIP_DEFLATED)
        for n in names:
            z.writestr(zipfile.ZipInfo(f"{group}/{n}.png", STAMP), pictures[n], zipfile.ZIP_DEFLATED)
    tmp.replace(out)
    return len(names)


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        raise SystemExit(__doc__)
    n = build(Path(sys.argv[1]), Path(sys.argv[2]) if len(sys.argv) == 3 else OUT)
    print(f"wrote {n} icons to {sys.argv[2] if len(sys.argv) == 3 else OUT}")
