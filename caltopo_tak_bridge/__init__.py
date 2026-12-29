"""CalTopo / SARTopo to TAK bridge."""
from __future__ import annotations

import os
import sys
from logging.handlers import RotatingFileHandler

__version__ = "1.0.2"


class LogFile(RotatingFileHandler):
    """The log file. When it can't be written (most often a full disk), this says so once on the console and
    carries on, instead of printing a Python error for every line of the log. It says so again when it can."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.failing = self._failed = False

    def emit(self, record) -> None:
        self._failed = False
        super().emit(record)
        if self.failing and not self._failed:
            self.failing = False
            _say(f"The log file {self.baseFilename} can be written again.")

    def handleError(self, record) -> None:
        self._failed = True
        if not self.failing:
            self.failing = True
            e = sys.exc_info()[1]
            from .files import disk_full
            _say(f"Can't write the log file {self.baseFilename} ({getattr(e, 'strerror', None) or e})."
                 + (" The disk is full: free some space." if disk_full(e) else "")
                 + " Until then the log only goes to the console, if there is one.")

    def rotate(self, source, dest) -> None:
        """Start a new log file. On Windows the old one can't be renamed while the setup page's Log screen is
        reading it: try again for a moment then, instead of failing."""
        from .files import replace
        if os.path.exists(source):
            replace(source, dest)


def _say(text: str) -> None:
    try:
        sys.stderr.write(text + "\n")
        sys.stderr.flush()
    except (AttributeError, OSError, ValueError):
        pass


def console_log_too(has_file: bool, windows: bool | None = None, stream=None) -> bool:
    """Whether to print the log as well as write it to its file. Not on Windows when nothing reads the printout:
    the startup task sends it to a file that is only replaced when the program itself restarts (often only when
    Windows restarts), so it would hold a second copy of the log that grows without limit."""
    windows = os.name == "nt" if windows is None else windows
    stream = sys.stderr if stream is None else stream
    if not has_file or not windows:
        return True
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError, OSError):
        return False
