"""The thirty-fifth review: each kind of TAK drawing against the README, the setup page on a phone, and the
limit on positions sent to CalTopo."""
import asyncio
import re
import time
from pathlib import Path

from caltopo_tak_bridge import fromtak, positions
from caltopo_tak_bridge.config import DEFAULTS, merge

ROOT = Path(__file__).resolve().parents[1]


def _drawn(typ, extra="", point="36.1,-86.7"):
    links = "".join(f'<link point="{p}"/>' for p in ("36.1,-86.7", "36.2,-86.7", "36.2,-86.6", "36.1,-86.6"))
    return (f'<event version="2.0" uid="X-{typ}" type="{typ}" how="h-e" time="2026-12-19T00:00:00Z" '
            f'start="2026-12-19T00:00:00Z" stale="2027-12-19T00:00:00Z"><point lat="36.1" lon="-86.7" hae="0" ce="9" le="9"/>'
            f'<detail><contact callsign="Drawn {typ}"/>{links}{extra}'
            f'<link uid="ANDROID-1" type="a-f-G-U-C" parent_callsign="Alpha 1" relation="p-p"/></detail></event>')


def test_what_the_readme_says_about_drawings_is_what_the_bridge_does():
    """The README said only circles and arrows weren't sent. Routes, ellipses and range and bearing lines
    weren't sent either, and nothing said so."""
    sent = {"a-u-G": "Marker", "b-m-p-s-m": "Marker", "u-d-f": "Shape", "u-d-r": "Shape"}
    not_sent = ["u-d-c-c", "u-d-c-e", "b-m-r", "u-rb-a"]          # circle, ellipse, route, range and bearing
    for typ, cls in sent.items():
        item = fromtak.parse(_drawn(typ))
        assert item is not None and item.cls == cls, typ
    for typ in not_sent:
        assert fromtak.parse(_drawn(typ)) is None, typ
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    page = (ROOT / "caltopo_tak_setup" / "web.py").read_text(encoding="utf-8")
    for text in (readme, page):
        said = " ".join(text.split())
        assert "Circles, ellipses, arrows, routes, and range and bearing lines drawn in TAK aren't sent" in said


def test_a_wide_table_scrolls_inside_its_card_on_a_phone():
    """On a phone the Status screen's map table and the To CalTopo screen's user table were wider than the
    screen, so the whole page slid sideways, menu and all."""
    css = (ROOT / "caltopo_tak_setup" / "static" / "page.css").read_text(encoding="utf-8")
    card = re.search(r"^\.card \{([^}]*)\}", css, re.M).group(1)
    assert "overflow-x:auto" in card.replace(" ", "")


def test_positions_turned_down_still_go_at_most_ten_a_second():
    """The README promises at most 10 positions a second to CalTopo. One turned down was followed straight away
    by the next, with no gap."""
    cfg = merge(DEFAULTS, {"to_caltopo": {"enabled": True, "connect_key": "KEY1", "every_seconds": 2}})
    ps = positions.PositionSender(cfg)
    for i in range(8):
        ps.on_cot("main", f'<event version="2.0" uid="U{i}" type="a-f-G-U-C" how="m-g"><point lat="36.{i}" lon="-86"/>'
                          f'<detail><contact callsign="USER{i}"/><__group name="Cyan"/></detail></event>')
    asked = []

    async def refuse(u):
        asked.append(time.monotonic())
        raise ValueError("CalTopo turned down the position (400)")

    async def fail(err):
        await asyncio.sleep(3600)
    ps.report = refuse
    ps.backoff.fail = fail

    async def go():
        t = asyncio.create_task(ps.run())
        await asyncio.sleep(2)
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass
    asyncio.run(go())
    assert len(asked) >= 2
    gaps = [b - a for a, b in zip(asked, asked[1:])]
    assert min(gaps) >= positions.REPORT_GAP * 0.9, gaps
