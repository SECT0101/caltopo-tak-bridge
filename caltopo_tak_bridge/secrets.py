"""Where the CalTopo secret and certificate passwords are kept.

They live in secrets.json beside the settings file, never in the settings file itself.

* On Windows each value is encrypted with the computer's own key (DPAPI, machine scope).
  Programs on this computer can read them; nobody can on another.
* Elsewhere (Docker, Linux) Windows encryption isn't available. Values are stored as typed in a
  file only its owner can read, so keep that folder private. Docker users can instead pass the
  values as environment variables, which always win over the file.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import sys
from datetime import datetime
from pathlib import Path

from . import files

log = logging.getLogger("secrets")
_said: set[str] = set()


def _say_once(text: str) -> None:
    if text not in _said:
        _said.add(text)
        log.error("%s", text)


class _Dpapi:
    LOCAL_MACHINE = 0x4
    UI_FORBIDDEN = 0x1
    tag = "dpapi:"

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        class Blob(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        self.ct, self.Blob = ctypes, Blob
        self.crypt32 = ctypes.windll.crypt32
        self.kernel32 = ctypes.windll.kernel32

    def _call(self, fn, data: bytes, flags: int) -> bytes:
        ct = self.ct
        buf = ct.create_string_buffer(data, len(data))
        src = self.Blob(len(data), ct.cast(buf, ct.POINTER(ct.c_char)))
        out = self.Blob()
        if not fn(ct.byref(src), None, None, None, None, flags, ct.byref(out)):
            raise OSError(f"Windows could not protect or read a saved value (error {ct.GetLastError()})")
        try:
            return ct.string_at(out.pbData, out.cbData)
        finally:
            self.kernel32.LocalFree(out.pbData)

    def protect(self, text: str) -> str:
        raw = self._call(self.crypt32.CryptProtectData, text.encode("utf-8"), self.LOCAL_MACHINE | self.UI_FORBIDDEN)
        return self.tag + base64.b64encode(raw).decode("ascii")

    def unprotect(self, blob: str) -> str:
        raw = self._call(self.crypt32.CryptUnprotectData, base64.b64decode(blob[len(self.tag):]), self.UI_FORBIDDEN)
        return raw.decode("utf-8")


class _Plain:
    tag = "plain:"

    def protect(self, text: str) -> str:
        return self.tag + text

    def unprotect(self, blob: str) -> str:
        return blob[len(self.tag):]


def _protector():
    return _Dpapi() if sys.platform == "win32" else _Plain()


class SecretsUnreadable(Exception):
    """The saved-passwords file is there but can't be read, so it isn't written over."""


class SecretStore:
    def __init__(self, folder: str | Path):
        self.file = Path(folder) / "secrets.json"
        self._p = None

    @property
    def p(self):
        if self._p is None:
            self._p = _protector()
        return self._p

    def _read(self, strict: bool = False) -> dict:
        """The saved values. strict (for a save): a file that is there but can't be opened just now (a virus
        scanner holding it, say) stops the save, which would otherwise write it back holding only the new values
        and lose all the others. One whose contents are damaged is kept beside it as secrets.json.damaged, and
        the save makes it afresh."""
        try:
            data = json.loads(self.file.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return {}
        except OSError as e:
            if strict:
                raise SecretsUnreadable(f"{self.file} can't be read just now ({e.strerror or e}), so nothing was "
                                        "saved or forgotten: that would lose the passwords already saved in it. "
                                        "Try again in a moment.") from e
            _say_once(f"{self.file} can't be read ({e}); the saved passwords in it are left out. Save them again on "
                      "the setup page.")
            return {}
        except ValueError as e:
            data = e
        values = data.get("values") if isinstance(data, dict) else None
        if not isinstance(values, dict):
            if strict:
                self._set_aside()
            else:
                _say_once(f"{self.file} is damaged ({data if isinstance(data, Exception) else 'not the saved passwords'}); "
                          "the saved passwords in it are left out. Save them again on the setup page.")
            return {}
        return {k: v for k, v in values.items() if isinstance(v, str)}

    def _set_aside(self) -> None:
        aside = self.file.with_name(self.file.name + ".damaged")
        try:
            files.replace(self.file, aside)
        except OSError as e:
            raise SecretsUnreadable(f"{self.file} is damaged and couldn't be set aside ({e.strerror or e}), so "
                                    "nothing was saved. Move it away, then save again.") from e
        log.warning("%s was damaged: kept as %s, and made afresh", self.file, aside)

    def names(self) -> set[str]:
        """The names of the saved values that can be read here."""
        return {k for k in self._read() if self._value(k)}

    def get(self, name: str, environ=os.environ) -> str:
        if not name:
            return ""
        if environ.get(name):
            return environ[name]
        return self._value(name)

    def _value(self, name: str) -> str:
        blob = self._read().get(name)
        if not blob:
            return ""
        if blob.startswith(_Dpapi.tag) and sys.platform != "win32":
            # Settings copied over from a Windows computer: its saved passwords are locked to that computer.
            _say_once(f"{name} was saved on a Windows computer and can only be read there. Save it again on the "
                      "setup page.")
            return ""
        try:
            return (_Dpapi() if blob.startswith(_Dpapi.tag) else _Plain()).unprotect(blob)
        except (OSError, ValueError) as e:
            # Saved on another Windows computer, or the file was changed by hand.
            _say_once(f"{name} can't be read on this computer ({e}). Save it again on the setup page.")
            return ""

    def set(self, values: dict[str, str]) -> None:
        """Save values. Empty ones are left as they were."""
        new = {k: v for k, v in values.items() if k and v}
        if not new:
            return               # nothing to save: leave the file alone, or the bridge would reconnect for nothing
        cur = self._read(strict=True)
        for k, v in new.items():
            cur[k] = self.p.protect(v)
        self._write(cur)

    def forget(self, names: list[str]) -> None:
        cur = self._read(strict=True)
        for n in names:
            cur.pop(n, None)
        self._write(cur)

    def _write(self, cur: dict) -> None:
        self.file.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps({"saved": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"), "values": cur}, indent=2)
        files.save(self.file, text, private=True)


def store_for(cfg: dict) -> SecretStore:
    return SecretStore(Path(cfg["_path"]).parent)
