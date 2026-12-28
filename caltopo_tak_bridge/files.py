"""Saving the bridge's and the setup page's files so that nothing reads half of one, a power cut straight after a
save can't spoil it, and on Windows a program that has the file open at that moment doesn't make the save fail.
Also the lock that keeps a second bridge from running on the same settings."""
from __future__ import annotations

import errno
import os
import sys
import time
from pathlib import Path


def disk_full(e: BaseException) -> bool:
    return isinstance(e, OSError) and e.errno == errno.ENOSPC


def replace(src, dst) -> None:
    """os.replace. On Windows a file can't be replaced or moved while another program has it open, even for a
    moment: the bridge or the setup page reading it, or a virus scanner looking at it. Try again for up to a
    second then, as pip does."""
    for wait in (0.02, 0.05, 0.1, 0.15, 0.25, 0.4):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if sys.platform != "win32":
                raise
            time.sleep(wait)
    os.replace(src, dst)


def write_new(path, data: str | bytes, private: bool = False, sync: bool = True) -> None:
    """Write a file in full. A private one is its owner's only from the first byte. With sync, it is on the
    disk when this returns: otherwise Windows, and some Linux file systems, can leave it empty or full of
    zeros after a power cut that comes soon after the save."""
    if isinstance(data, str):
        data = data.replace("\n", os.linesep).encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600 if private else 0o666)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
        if sync:
            fh.flush()
            os.fsync(fh.fileno())


def save(path, data: str | bytes, private: bool = False, sync: bool = True) -> None:
    """Replace a file's contents. It is written in full beside the old one first, so whoever reads it gets the
    old file or the new one, never part of one, and a failed save (a full disk) leaves the old one as it was."""
    path = Path(path)
    tmp = path.with_suffix(".tmp")
    try:
        write_new(tmp, data, private, sync)
        replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def lock(path):
    """Hold a lock on this file for as long as this program runs: the open file, or None when another program
    holds it. The lock goes when the program ends, however it ends, so it is never left behind. OSError when the
    file can't be made or opened."""
    fh = open(path, "a+b")      # noqa: SIM115 - kept open on purpose
    try:
        if sys.platform == "win32":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh
