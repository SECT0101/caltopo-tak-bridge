"""Loading the settings file, plus this computer's own settings laid over it.

config.yaml is the settings file. The setup page writes its changes into config.local.yaml
beside it, and the bridge lays that over config.yaml. Paths to certificates are taken as
relative to the folder the settings file is in.
"""
from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any

import yaml

DIRECTIONS = ("both", "receive", "send")
TRACK_DISPLAYS = ("position", "trail", "full")
TEAM_COLORS = ("White", "Yellow", "Orange", "Magenta", "Red", "Maroon", "Purple", "Dark Blue", "Blue", "Cyan", "Teal",
               "Green", "Dark Green", "Brown")
USER_CHOICES = ("all", "chosen")
SHOW_KEYS = ("markers", "lines", "areas", "assignments", "clues", "live_tracks", "finished_tracks")

MAP_DEFAULTS: dict[str, Any] = {
    "direction": "both",          # both | receive (CalTopo to TAK only) | send (TAK to CalTopo only)
    "channel": "main",            # which TAK connection (certificate) the map's items go out on
    "tracks_channel": "",         # live tracks on their own connection; "" = same as channel
    "show": {
        "markers": True,
        "lines": True,
        "areas": True,
        "assignments": True,
        "clues": True,
        "live_tracks": False,
        "finished_tracks": False,
    },
    "track_display": "trail",     # position | trail | full
    "trail_minutes": 15,
    "live_minutes": 15,           # a live track that hasn't reported in this long is taken off TAK
    "folders_only": [],           # only items in these CalTopo folders (empty = every folder)
    "folders_skip": [],           # never items in these folders
    "max_age_hours": 0,           # skip items not changed in this many hours (0 = off)
    "live_track_folder": "live track",  # lines in a folder whose name holds this are treated as live tracks
    "live_track_names": [],       # lines with these titles are treated as live tracks
    # Live tracks show as a round team dot in this TAK team color, like TAK users do.
    # "" = a military ground unit symbol instead.
    "live_track_team": "Cyan",
    "assignment_colors": {
        "DRAFT": "#9E9E9E",
        "PREPARED": "#FFD600",
        "INPROGRESS": "#FF6D00",
        "COMPLETED": "#2E7D32",
    },
    "label_prefix": "",           # put in front of every callsign, e.g. "SAR " ("" = nothing)
    # TAK to CalTopo: markers, lines and areas that TAK users draw. Needs a CalTopo credential that can
    # edit the map, and direction both or send.
    "send_tak_items": False,
    "tak_items_from": "",         # take them from this TAK connection ("" = the map's own connection)
    "tak_items_folder": "From TAK",   # put them in this CalTopo folder ("" = no folder)
}

DEFAULTS: dict[str, Any] = {
    "site": "",
    "caltopo": {
        "url": "https://caltopo.com",
        "team_id": "",
        "credential_id_env": "CALTOPO_CREDENTIAL_ID",
        "credential_secret_env": "CALTOPO_CREDENTIAL_SECRET",
        "update_seconds": 10,
        "full_refresh_minutes": 10,
        "timeout_seconds": 20,
        "verify_tls": True,
    },
    "tak": {
        "host": "",
        "port": 8089,
        "ca_file": "",
        "verify_hostname": True,
        "strict_x509": True,
        "channels": {},
        "resend_seconds": 120,
        "stale_minutes": 10,
        "track_stale_minutes": 5,
        # CalTopo markers show CalTopo's own pictures, from the CalTopo icon set the bridge comes with.
        # Every TAK device and CloudTAK needs that set installed; false = the nearest standard TAK icons.
        "caltopo_icons": True,
        "api_port": 8443,        # TAK Server's web port, for pushing the icon set to TAK Server (Data Packages)
    },
    # TAK users' positions to CalTopo, through CalTopo's custom tracker link (no sign-in needed).
    "to_caltopo": {
        "enabled": False,
        "connect_key": "",        # made-up key, letters and digits; locators in CalTopo use <key>-<callsign>
        "users": "all",           # all | chosen
        "callsigns": [],          # with users: chosen, these callsigns
        "groups": [],             # and everyone in these TAK teams (colors), e.g. ["Cyan"]
        "channels": [],           # only listen on these TAK connections ([] = all of them)
        "every_seconds": 10,      # report each user at most this often
        "still_seconds": 60,      # report a user who isn't moving this often, so they stay live
        "min_move_meters": 5,     # smaller moves wait for the still_seconds report
        # Show the bridge in TAK as a contact (a dot at this spot). Some TAK Servers only pass users'
        # positions to a connection that reports a position of its own.
        "announce": False,
        "announce_callsign": "CalTopo Bridge",
        "announce_team": "Cyan",
        "announce_lat": 0.0,
        "announce_lon": 0.0,
    },
    "defaults": copy.deepcopy(MAP_DEFAULTS),
    "maps": [],
    "backoff": {"steps_seconds": [5, 15, 60, 300], "max_consecutive_failures": 20},
    "status_file": "status.json",
    "logging": {"level": "INFO", "file": "", "max_mb": 10, "backups": 5, "cot_debug": False},
}


class ConfigError(ValueError):
    pass


def merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and v.get("__delete__"):
            out.pop(k, None)
        elif isinstance(v, dict) and isinstance(out.get(k), dict) and k != "assignment_colors":
            out[k] = merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def local_path(path: str | Path) -> Path:
    p = Path(path)
    return p.with_name(f"{p.stem}.local.yaml")


def read_yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        raw = path.read_bytes()
    except OSError as e:
        raise ConfigError(f"{path.name} can't be read: {e.strerror or e}") from e
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        # Saved in Windows' older text format (Notepad's "ANSI"), with a curly quote or accented letter in it.
        line = raw[:e.start].count(b"\n") + 1
        raise ConfigError(f"{path.name} isn't saved as UTF-8 text, so line {line} can't be read. Open it in Notepad, "
                          "choose File, Save As, set Encoding to UTF-8, and save it.") from e
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as e:
        # A typo in the file. Say where, in words the setup page and log can show.
        mark = getattr(e, "problem_mark", None)
        where = f" near line {mark.line + 1}" if mark else ""
        raise ConfigError(f"{path.name} can't be read{where}: {getattr(e, 'problem', None) or e}") from e
    if not isinstance(data, dict):
        raise ConfigError(f"{path} should hold settings, not {type(data).__name__}")
    return data


def map_settings(cfg: dict, m: dict) -> dict:
    """One map's settings: the defaults with the map's own laid over them."""
    out = merge(cfg["defaults"], {k: v for k, v in m.items() if k not in ("id", "title")})
    out["id"] = str(m.get("id") or "").strip()
    from .cot import NAME_CONTROL   # the title goes into the log: a line break in it would make a line of its own
    out["title"] = NAME_CONTROL.sub("", str(m.get("title") or "")) or out["id"]
    return out


def _resolve(base: Path, p: str) -> str:
    if not p:
        return ""
    q = Path(p)
    return str(q if q.is_absolute() else (base / q))


# Settings that must be numbers, with the smallest and largest value that makes sense.
NUMBERS = {
    "caltopo": {"update_seconds": (2, 3600), "full_refresh_minutes": (1, 1440), "timeout_seconds": (1, 300)},
    "tak": {"port": (1, 65535), "api_port": (1, 65535), "resend_seconds": (10, 3600), "stale_minutes": (1, 1440), "track_stale_minutes": (1, 1440)},
    "to_caltopo": {"every_seconds": (2, 3600), "still_seconds": (10, 3600), "min_move_meters": (0, 10000),
                   "announce_lat": (-90, 90), "announce_lon": (-180, 180)},
    "backoff": {"max_consecutive_failures": (1, 1000)},
    "logging": {"max_mb": (1, 1000), "backups": (0, 100)},
}
MAP_NUMBERS = {"trail_minutes": (1, 1440), "live_minutes": (1, 1440), "max_age_hours": (0, 100000)}
LISTS = {"to_caltopo": ("callsigns", "groups", "channels")}
MAP_LISTS = ("folders_only", "folders_skip", "live_track_names")
# Settings that must be text. A number here (a team ID or key typed as digits) is taken as text.
TEXTS = {
    "": ("site", "status_file"),
    "caltopo": ("url", "team_id", "credential_id_env", "credential_secret_env"),
    "tak": ("host", "ca_file"),
    "to_caltopo": ("connect_key", "users", "announce_callsign", "announce_team"),
    "logging": ("level", "file"),
}
CHANNEL_TEXTS = ("cert_file", "key_file", "key_password_env")
MAP_TEXTS = ("direction", "channel", "tracks_channel", "track_display", "live_track_folder", "live_track_team",
             "label_prefix", "tak_items_from", "tak_items_folder")
# Settings that are on or off.
BOOLS = {
    "caltopo": ("verify_tls",),
    "tak": ("verify_hostname", "strict_x509", "caltopo_icons"),
    "to_caltopo": ("enabled", "announce"),
    "logging": ("cot_debug",),
}
MAP_BOOLS = ("send_tak_items",)
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
_YES = ("true", "yes", "on", "1")
_NO = ("false", "no", "off", "0", "")


def _number(v):
    """A setting's value as a number (a number typed in quotes counts), or None."""
    if isinstance(v, bool):
        return None
    if isinstance(v, str):
        try:
            v = float(v.strip()) if "." in v else int(v.strip())
        except ValueError:
            return None
    return v if isinstance(v, (int, float)) and v == v else None


def _number_problem(where: str, v, lo: float, hi: float) -> str | None:
    n = _number(v)
    if n is None or not lo <= n <= hi:
        return f"{where} should be a number from {lo:g} to {hi:g}, not {str(v)[:40]!r}"
    return None


def _fix_numbers(section: dict, fields: dict) -> None:
    for k in fields:
        if isinstance(section.get(k), str) and _number(section[k]) is not None:
            section[k] = _number(section[k])


def _fix_text(section: dict, k: str, where: str, problems: list) -> None:
    """Make section[k] text: blank stays blank, a number becomes its digits, anything else is a mistake."""
    v = section.get(k)
    if v is None:
        section[k] = ""
    elif isinstance(v, bool) or not isinstance(v, (str, int, float)):
        problems.append(f"{where} should be text, not {str(v)[:40]!r} (put it in quotes)")
    elif not isinstance(v, str):
        section[k] = str(v)


def _fix_bool(section: dict, k: str, where: str, problems: list) -> None:
    """Make section[k] true or false. "false" in quotes is false, not true."""
    v = section.get(k)
    if isinstance(v, bool):
        return
    t = str(v).strip().lower() if isinstance(v, (str, int)) or v is None else None
    if v is None or t in _NO:
        section[k] = False
    elif t in _YES:
        section[k] = True
    else:
        problems.append(f"{where} should be true or false, not {str(v)[:40]!r}")


def _fix_list_items(section: dict, k: str, where: str, problems: list) -> None:
    items = section.get(k)
    if not isinstance(items, list):
        return
    if not all(isinstance(x, (str, int, float)) and not isinstance(x, bool) for x in items):
        problems.append(f"{where} should be a list of names, for example [\"one\", \"two\"]")
        return
    section[k] = [str(x) for x in items]


def shape_problems(cfg: dict) -> list[str]:
    """Mistakes in the kind of value (text where a number goes, a list where a section goes) that would
    otherwise stop the bridge with a Python error. Said in words, with the setting's name."""
    problems = []
    for section, default in DEFAULTS.items():
        if isinstance(default, dict) and not isinstance(cfg.get(section), dict):
            problems.append(f"{section}: should be a section of settings, not {type(cfg.get(section)).__name__}")
    if problems:
        return problems
    for section, fields in NUMBERS.items():
        for k, (lo, hi) in fields.items():
            p = _number_problem(f"{section}.{k}", cfg[section].get(k), lo, hi)
            if p:
                problems.append(p)
        _fix_numbers(cfg[section], fields)
    for section, keys in TEXTS.items():
        for k in keys:
            _fix_text(cfg[section] if section else cfg, k, f"{section}.{k}" if section else k, problems)
    for section, keys in BOOLS.items():
        for k in keys:
            _fix_bool(cfg[section], k, f"{section}.{k}", problems)
    level = cfg["logging"].get("level")
    if isinstance(level, str):
        cfg["logging"]["level"] = level.strip().upper() or "INFO"
        if cfg["logging"]["level"] not in LOG_LEVELS:
            problems.append(f"logging.level should be one of {', '.join(LOG_LEVELS)}, not {level[:40]!r}")
    steps = cfg["backoff"].get("steps_seconds")
    if not isinstance(steps, list) or not steps or any(_number_problem("", s, 1, 86400) for s in steps):
        problems.append("backoff.steps_seconds should be a list of seconds, for example [5, 15, 60, 300]")
    else:
        cfg["backoff"]["steps_seconds"] = [_number(s) for s in steps]
    for section, keys in LISTS.items():
        for k in keys:
            if not isinstance(cfg[section].get(k), list):
                problems.append(f"{section}.{k} should be a list, for example [] or [\"one\", \"two\"]")
            else:
                _fix_list_items(cfg[section], k, f"{section}.{k}", problems)
    if not isinstance(cfg["tak"].get("channels"), dict) or not all(isinstance(v, dict) for v in cfg["tak"]["channels"].values()):
        problems.append("tak.channels should hold one section per connection, each with cert_file and key_file")
    else:
        # A connection named with digits only (1:) is still found by name from the maps.
        cfg["tak"]["channels"] = {str(n): ch for n, ch in cfg["tak"]["channels"].items()}
        for name, ch in cfg["tak"]["channels"].items():
            if ch.get("__delete__"):
                continue
            for k in CHANNEL_TEXTS:
                if k in ch:
                    _fix_text(ch, k, f"tak.channels.{str(name)[:40]}.{k}", problems)
    if not isinstance(cfg.get("maps"), list) or not all(isinstance(m, dict) for m in cfg["maps"]):
        problems.append("maps should be a list, with \"- id: ABCD1\" for each map")
        return problems
    for i, m in enumerate([cfg["defaults"]] + cfg["maps"]):
        where = "defaults" if i == 0 else f"map {str(m.get('id') or i)[:40]!r}"
        for k, (lo, hi) in MAP_NUMBERS.items():
            if k in m:
                p = _number_problem(f"{where}: {k}", m[k], lo, hi)
                if p:
                    problems.append(p)
        _fix_numbers(m, MAP_NUMBERS)
        for k in MAP_LISTS:
            if k in m and not isinstance(m[k], list):
                problems.append(f"{where}: {k} should be a list, for example [] or [\"Ops\"]")
            elif k in m:
                _fix_list_items(m, k, f"{where}: {k}", problems)
        for k in MAP_TEXTS:
            if k in m:
                _fix_text(m, k, f"{where}: {k}", problems)
        for k in MAP_BOOLS:
            if k in m:
                _fix_bool(m, k, f"{where}: {k}", problems)
        for k in ("show", "assignment_colors"):
            if k in m and not isinstance(m[k], dict):
                problems.append(f"{where}: {k} should be a section of settings")
        if isinstance(m.get("show"), dict):
            for k in list(m["show"]):
                _fix_bool(m["show"], k, f"{where}: show.{k}", problems)
        if isinstance(m.get("assignment_colors"), dict):
            for k in list(m["assignment_colors"]):
                _fix_text(m["assignment_colors"], k, f"{where}: assignment_colors.{k}", problems)
    return problems


CALTOPO_URL = re.compile(r"https?://[A-Za-z0-9.\-]+(:\d{1,5})?/?")
ACCOUNT_ID = re.compile(r"[A-Za-z0-9_\-]{1,64}")     # goes into CalTopo addresses: no slashes or dots
TAK_HOST = re.compile(r"[A-Za-z0-9.\-]{1,253}|[0-9A-Fa-f:]{2,39}")


def host_problem(host: str, port_where: str = "in its own box") -> str | None:
    """Why a TAK Server address won't work, in words, or None if it looks right."""
    h = str(host or "").strip()
    if not h or TAK_HOST.fullmatch(h):
        return None
    if "://" in h or "/" in h:
        return "should be the server's name only, like tak.example.org, without https:// or a slash"
    if re.fullmatch(r"[A-Za-z0-9.\-]+:\d+", h):
        return f"should be the server's name only, like tak.example.org. The port goes {port_where}"
    return "should be the server's name, like tak.example.org, or its address, like 192.168.1.20"


def validate(cfg: dict) -> list[str]:
    problems = []
    if not cfg["caltopo"]["url"]:
        problems.append("caltopo.url is empty")
    elif not CALTOPO_URL.fullmatch(cfg["caltopo"]["url"]):
        problems.append("caltopo.url should look like https://caltopo.com or http://192.168.1.20:8080")
    if int(cfg["caltopo"]["update_seconds"]) < 2:
        problems.append("caltopo.update_seconds must be 2 or more")
    if not cfg["tak"]["host"]:
        problems.append("tak.host is empty")
    elif host_problem(cfg["tak"]["host"], "under port:"):
        problems.append(f"tak.host {host_problem(cfg['tak']['host'], 'under port:')}")
    if cfg["caltopo"]["team_id"] and not ACCOUNT_ID.fullmatch(cfg["caltopo"]["team_id"]):
        problems.append("caltopo.team_id is letters, digits, dashes and underscores only")
    if not cfg["tak"]["channels"]:
        problems.append("tak.channels has no connection (certificate) set up")
    for name, ch in cfg["tak"]["channels"].items():
        for what in ("cert_file", "key_file"):
            if ch.get(what) and not Path(ch[what]).exists():
                problems.append(f"TAK connection {name}: {ch[what]} doesn't exist yet")
    if cfg["tak"].get("ca_file") and not Path(cfg["tak"]["ca_file"]).exists():
        problems.append(f"TAK server certificate authority {cfg['tak']['ca_file']} doesn't exist yet")
    tc = cfg["to_caltopo"]
    if tc["users"] not in USER_CHOICES:
        problems.append(f"to_caltopo.users must be one of {', '.join(USER_CHOICES)}")
    if tc["enabled"] and not re.sub(r"[^A-Za-z0-9]", "", str(tc["connect_key"] or "")):
        problems.append("to_caltopo is turned on but has no connect_key")
    if float(tc["every_seconds"]) < 2:
        problems.append("to_caltopo.every_seconds must be 2 or more")
    if tc["announce"] and not (float(tc["announce_lat"]) or float(tc["announce_lon"])):
        problems.append("to_caltopo.announce is on but announce_lat and announce_lon are not set")
    for ch in tc["channels"]:
        if ch not in cfg["tak"]["channels"]:
            problems.append(f"to_caltopo: there is no TAK connection called {ch!r}")
    seen = set()
    for m in cfg["maps"]:
        ms = map_settings(cfg, m)
        if not ms["id"]:
            problems.append("a map has no id")
            continue
        if not re.fullmatch(r"[A-Za-z0-9]{1,40}", str(ms["id"])):
            problems.append(f"map {str(ms['id'])[:40]!r}: a CalTopo map ID is letters and digits only")
            continue
        if ms["id"] in seen:
            problems.append(f"map {ms['id']} is listed twice")
        seen.add(ms["id"])
        if ms["direction"] not in DIRECTIONS:
            problems.append(f"map {ms['id']}: direction must be one of {', '.join(DIRECTIONS)}")
        if ms["track_display"] not in TRACK_DISPLAYS:
            problems.append(f"map {ms['id']}: track_display must be one of {', '.join(TRACK_DISPLAYS)}")
        for ch in (ms["channel"], ms["tracks_channel"], ms["tak_items_from"]):
            if ch and ch not in cfg["tak"]["channels"]:
                problems.append(f"map {ms['id']}: there is no TAK connection called {ch!r}")
    return problems


def load_config(path: str | Path, check: bool = True) -> dict:
    p = Path(path).resolve()
    if not p.exists():
        raise ConfigError(f"settings file {p} not found")
    cfg = merge(DEFAULTS, read_yaml(p))
    cfg = merge(cfg, read_yaml(local_path(p)))
    shapes = shape_problems(cfg)
    if shapes:     # always, even for the setup page: these would stop the bridge or the page with a Python error
        raise ConfigError(f"settings problems in {p.name} or {local_path(p).name}:\n  " + "\n  ".join(shapes))
    cfg["_path"] = str(p)
    base = p.parent
    t = cfg["tak"]
    t["ca_file"] = _resolve(base, t.get("ca_file", ""))
    for name, ch in list(t["channels"].items()):
        if not isinstance(ch, dict) or ch.get("__delete__"):
            t["channels"].pop(name)
            continue
        ch = merge({"cert_file": "", "key_file": "", "key_password_env": ""}, ch)
        ch["cert_file"] = _resolve(base, ch["cert_file"])
        ch["key_file"] = _resolve(base, ch["key_file"]) or ch["cert_file"]
        t["channels"][name] = ch
    # Never off: the setup page and Docker's health check read it. Left empty, it is the usual name, the same
    # one the health check looks for.
    cfg["status_file"] = _resolve(base, str(cfg.get("status_file") or "status.json"))
    if cfg["logging"].get("file"):
        cfg["logging"]["file"] = _resolve(base, cfg["logging"]["file"])
    if check:
        problems = validate(cfg)
        if problems:
            raise ConfigError("settings problems:\n  " + "\n  ".join(problems))
    return cfg
