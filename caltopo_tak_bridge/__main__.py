"""python -m caltopo_tak_bridge <command> -c config.yaml

  run            run the bridge
  check-config   read the settings and every TAK certificate; nothing is sent
  list-maps      list your CalTopo maps, with their IDs
  check-caltopo  read each chosen map once and say what would go to TAK
  check-tak      connect to TAK once on each connection, then disconnect
  print-cot      turn a saved CalTopo map file (JSON) into TAK messages and print them
  set-secret     save the CalTopo secret or a certificate password (typed in hidden)
  health         exit 0 if the running bridge reported in the last minute (for Docker's health check)
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import logging
import os
import signal
import sys


def _logging(cfg: dict, to_file: bool = True) -> None:
    from . import LogFile, console_log_too
    lc = cfg["logging"]
    handlers: list[logging.Handler] = []
    trouble = ""
    # Only the running bridge writes the log file. The other commands are often run from an Administrator
    # window, and a log file set to somewhere else in the settings would then be made or renamed with those rights.
    if to_file and lc.get("file"):
        from pathlib import Path
        try:
            Path(lc["file"]).parent.mkdir(parents=True, exist_ok=True)
            handlers.append(LogFile(lc["file"], maxBytes=int(lc.get("max_mb") or 10) * 1024 * 1024,
                                    backupCount=int(lc.get("backups") or 5), encoding="utf-8"))
        except OSError as e:
            # A log file that can't be written isn't worth stopping the bridge for: log to the console.
            trouble = f"can't write the log file {lc['file']} ({e.strerror or e}); logging to the console only"
    if console_log_too(bool(handlers)):
        handlers.insert(0, logging.StreamHandler())
    logging.basicConfig(level="DEBUG" if lc.get("cot_debug") else lc["level"],
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", handlers=handlers)
    if trouble:
        logging.getLogger("bridge").warning(trouble)


async def _run(cfg: dict) -> int:
    from .bridge import Bridge
    b = Bridge(cfg)
    loop = asyncio.get_running_loop()
    for s in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(s, b.stopped.set)
        except NotImplementedError:
            pass
    return await b.run()


def _client(cfg: dict):
    from .caltopo import CalTopoClient
    from .secrets import store_for
    cc, st = cfg["caltopo"], store_for(cfg)
    return CalTopoClient(cc["url"], cc["team_id"], st.get(cc["credential_id_env"]), st.get(cc["credential_secret_env"]),
                         float(cc["timeout_seconds"]), verify_tls=bool(cc.get("verify_tls", True)))


def check_config(cfg: dict) -> int:
    from .config import map_settings
    from .secrets import store_for
    from .tak import make_ssl_context
    st = store_for(cfg)
    ok = True
    for name, ch in cfg["tak"]["channels"].items():
        try:
            make_ssl_context(cfg["tak"], ch, st.get(ch.get("key_password_env", "")))
            print(f"TAK connection {name}: certificate {ch['cert_file']} OK")
        except Exception as e:  # noqa: BLE001
            ok = False
            print(f"TAK connection {name}: certificate problem: {e}")
    cc = cfg["caltopo"]
    have = bool(st.get(cc["credential_id_env"]) and st.get(cc["credential_secret_env"]))
    print(f"CalTopo: {cc['url']}, team {cc['team_id'] or '(none)'}, credential {'saved' if have else 'NOT saved'}, "
          f"checking every {cc['update_seconds']} s")
    for m in cfg["maps"]:
        ms = map_settings(cfg, m)
        shown = ", ".join(k.replace("_", " ") for k, v in ms["show"].items() if v)
        print(f"  map {ms['id']} ({ms['title']}): {ms['direction']}, to TAK connection {ms['channel']}; shows {shown}")
    print(f"TAK: {cfg['tak']['host']}:{cfg['tak']['port']}")
    return 0 if ok else 1


def _plain(text) -> str:
    """Text from CalTopo (map titles and folders anyone on the team can write, error messages), without control
    characters: an escape sequence printed to a terminal could change what the window shows."""
    from .cot import NAME_CONTROL
    return NAME_CONTROL.sub("", str(text))


async def list_maps(cfg: dict) -> int:
    from .caltopo import CalTopoError
    c = _client(cfg)
    try:
        maps = await c.list_maps()
    except CalTopoError as e:
        print(f"Couldn't read the list of maps: {_plain(e)}", file=sys.stderr)
        return 1
    finally:
        await c.close()
    for m in maps:
        print(f"{_plain(m['id']):8}  {_plain(m['title'])}" + (f"   [{_plain(m['folder'])}]" if m["folder"] else ""))
    print(f"{len(maps)} maps")
    return 0


async def check_caltopo(cfg: dict) -> int:
    from .caltopo import MapCache
    from .config import map_settings
    from .mapping import Mapper
    c = _client(cfg)
    rc = 0
    try:
        for m in cfg["maps"]:
            ms = map_settings(cfg, m)
            try:
                cache = MapCache(ms["id"])
                cache.apply(await c.since(ms["id"], 0), full=True)
                items = Mapper(cfg, ms).items(cache)
                kinds: dict[str, int] = {}
                for it in items.values():
                    kinds[it.kind] = kinds.get(it.kind, 0) + 1
                print(f"{ms['id']} ({_plain(ms['title'])}): {len(cache.features)} items on the map, {len(items)} would go to TAK {kinds}")
            except Exception as e:  # noqa: BLE001
                rc = 1
                print(f"{ms['id']} ({_plain(ms['title'])}): FAILED {_plain(e)}")
    finally:
        await c.close()
    return rc


async def check_tak(cfg: dict) -> int:
    from .secrets import store_for
    from .tak import probe
    t, st, rc = cfg["tak"], store_for(cfg), 0
    for name, ch in t["channels"].items():
        problem = await probe(t, ch, st.get(ch.get("key_password_env", "")))
        if problem:
            rc = 1
            print(f"{name}: FAILED {problem}")
        else:
            print(f"{name}: connected to {t['host']}:{t['port']}, and TAK Server accepted the certificate")
    return rc


def print_cot(cfg: dict, path: str) -> int:
    from .caltopo import MapCache
    from .config import map_settings
    from .mapping import Mapper
    try:
        with open(path, encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as e:
        print(f"Couldn't read {path}: {e}", file=sys.stderr)
        return 1
    data = data.get("result", data) if isinstance(data, dict) else data
    if not isinstance(data, dict):
        print(f"{path} isn't a saved CalTopo map: it should hold the map's features.", file=sys.stderr)
        return 1
    if "state" not in data and "features" in data:
        data = {"state": {"features": data["features"]}}
    ms = map_settings(cfg, cfg["maps"][0] if cfg["maps"] else {"id": "FILE"})
    cache = MapCache(ms["id"])
    cache.apply(data, full=True)
    for it in Mapper(cfg, ms).items(cache).values():
        print(f"# {it.kind} -> {it.channel}")
        print(it.xml)
    return 0


def set_secret(cfg: dict, name: str) -> int:
    from .secrets import SecretsUnreadable, store_for
    value = getpass.getpass(f"Value for {name} (hidden): ")
    if not value:
        print("Nothing typed; nothing saved.")
        return 1
    st = store_for(cfg)
    try:
        st.set({name: value})
    except SecretsUnreadable as e:
        print(e, file=sys.stderr)
        return 1
    print(f"Saved {name} in {st.file}")
    return 0


def _status_path(path):
    """Where the status file is, read straight from the settings files, so it is found even while the
    settings can't be used yet."""
    from pathlib import Path

    from .config import ConfigError, local_path, read_yaml
    p = Path(path).resolve()
    name = "status.json"
    for f in (p, local_path(p)):
        try:
            got = read_yaml(f)
        except (ConfigError, OSError):
            continue
        if isinstance(got, dict) and "status_file" in got:
            # The same rule as the settings: a later file wins, and empty there means the usual name.
            name = got.get("status_file") or "status.json"
    sp = Path(str(name))
    return sp if sp.is_absolute() else p.parent / sp


def health(path: str) -> int:
    """For Docker's health check: the running bridge writes its status file every 5 seconds (every 10 while it
    waits for its settings), stopped or not."""
    import time
    try:
        age = time.time() - float(json.loads(_status_path(path).read_text(encoding="utf-8")).get("time", 0))
    except Exception as e:  # noqa: BLE001
        print(f"not reporting: {e}")
        return 1
    print(f"reported {age:.0f} seconds ago")
    return 0 if age < 60 else 1


def _wait_for_settings(path: str):
    """For a first start (Docker, or a new Windows install): make config.yaml from the example if there
    is none, then wait until the settings are complete instead of stopping and being restarted over and over."""
    import time
    from pathlib import Path

    from .config import ConfigError, load_config
    p = Path(path)
    if not p.exists():
        example = Path(__file__).resolve().parent.parent / "config.example.yaml"
        if example.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
            print(f"Made {p} from config.example.yaml", flush=True)
    said = None
    while True:
        try:
            return load_config(p)
        except ConfigError as e:
            if str(e) != said:
                said = str(e)
                print(f"Waiting for the settings to be finished (setup page, or {p}):\n{e}", file=sys.stderr, flush=True)
            _say_waiting(p, str(e))
        time.sleep(10)


def _say_waiting(path, why: str) -> None:
    """Tell the setup page's Status screen (and Docker's health check) that the bridge is up, and what it is
    waiting for."""
    import time

    from . import __version__, files
    try:
        files.save(_status_path(path), json.dumps({"time": time.time(), "waiting": why, "version": __version__}),
                   sync=False)
    except OSError:
        pass


def main(argv=None) -> int:
    from .config import ConfigError, load_config
    ap = argparse.ArgumentParser(prog="caltopo_tak_bridge", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["run", "check-config", "list-maps", "check-caltopo", "check-tak", "print-cot",
                                        "set-secret", "health"])
    ap.add_argument("-c", "--config", default="config.yaml")
    ap.add_argument("arg", nargs="?", help="the JSON file for print-cot, or the name for set-secret")
    # Intermixed, so that "print-cot -c config.yaml map.json" (the order the README uses) also works on
    # Python 3.11 and early 3.12: their argparse refused a file name or secret name that came after -c.
    a = ap.parse_intermixed_args(argv)
    if os.name != "nt":
        os.umask(0o077)       # files the bridge makes (logs, status, saved passwords) are its owner's only
    if a.command == "health":
        return health(a.config)
    if a.command == "run":
        # One bridge per settings folder. Two would both send every TAK drawing to CalTopo, so it would be there
        # twice, and both would send every map to TAK. A second one, such as the README's run command typed
        # while the bridge already runs, stops here.
        from pathlib import Path

        from .files import lock
        folder = Path(a.config).resolve().parent
        try:
            held = lock(folder / "bridge.lock") if folder.is_dir() else True
        except OSError as e:          # a folder the bridge can't write to: it can't check, so it carries on
            print(f"Can't use {folder / 'bridge.lock'} ({e.strerror or e}), so this bridge can't check that no other "
                  "bridge is running with these settings.", file=sys.stderr)
            held = True
        if held is None:
            print(f"Another bridge is already running with the settings in {folder}, so this one stops: two would "
                  "send everything twice. The one already running carries on. To run the bridge by hand instead, "
                  "stop that one first. The Stop button on the setup page only pauses it, so it still counts as "
                  "running.", file=sys.stderr)
            return 5
    try:
        if a.command == "run":
            # Docker stops a container with SIGTERM, which the first process in a container ignores unless it
            # handles it: stop straight away while still waiting for the settings. (The running bridge handles
            # it in _run.)
            signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
            cfg = _wait_for_settings(a.config)
        else:
            cfg = load_config(a.config, check=a.command in ("check-config", "check-caltopo", "check-tak"))
    except ConfigError as e:
        print(e, file=sys.stderr)
        return 2
    _logging(cfg, to_file=a.command == "run")
    if a.command == "run":
        return asyncio.run(_run(cfg))
    if a.command == "check-config":
        return check_config(cfg)
    if a.command == "list-maps":
        return asyncio.run(list_maps(cfg))
    if a.command == "check-caltopo":
        return asyncio.run(check_caltopo(cfg))
    if a.command == "check-tak":
        return asyncio.run(check_tak(cfg))
    if not a.arg:
        ap.error(f"{a.command} needs one more word: " + ("the JSON file" if a.command == "print-cot" else "the name to save"))
    if a.command == "print-cot":
        return print_cot(cfg, a.arg)
    return set_secret(cfg, a.arg)


if __name__ == "__main__":
    sys.exit(main())
