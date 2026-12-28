"""The thirtieth review: Windows-only things. A second copy of the log that grew without limit, and accented
letters garbled by Windows PowerShell 5.1 (the PowerShell that runs CaltopoBridge.ps1)."""
import io
import re
import subprocess
import sys
from pathlib import Path

from caltopo_tak_bridge import console_log_too

ROOT = Path(__file__).resolve().parent.parent
PS1 = ROOT / "deploy" / "windows" / "CaltopoBridge.ps1"


class _Tty(io.StringIO):
    def isatty(self):
        return True


def test_no_second_log_copy_from_windows_startup_task():
    """Before: on Windows the startup task sent everything the bridge printed to service-console.log.err, which is
    only replaced when the bridge itself restarts, so it held a second copy of the log that grew without limit."""
    assert console_log_too(True, windows=True, stream=io.StringIO()) is False       # the startup task: a file
    assert console_log_too(True, windows=True, stream=_Tty()) is True               # -Run in a PowerShell window
    assert console_log_too(False, windows=True, stream=io.StringIO()) is True       # no log file: print it
    assert console_log_too(True, windows=False, stream=io.StringIO()) is True       # Docker: docker compose logs


def test_the_bridge_uses_it(tmp_path):
    """The bridge's own logging set-up, run as on Windows under the startup task."""
    code = (
        "import io, logging, sys, caltopo_tak_bridge as pkg, caltopo_tak_bridge.__main__ as m\n"
        "real = pkg.console_log_too\n"
        "pkg.console_log_too = lambda has_file: real(has_file, windows=True, stream=io.StringIO())\n"
        f"m._logging({{'logging': {{'file': {str(tmp_path / 'logs' / 'bridge.log')!r}, 'level': 'INFO'}}}})\n"
        "print(sorted(type(h).__name__ for h in logging.getLogger().handlers))\n")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "['LogFile']", out.stdout + out.stderr


def test_windows_powershell_reads_the_bridges_files_as_utf8():
    """Before: -Status read status.json and bridge.log without -Encoding, which Windows PowerShell 5.1 takes as
    the older Windows text format, so accented letters in map and TAK user names came out garbled."""
    reads = [ln.strip() for ln in PS1.read_text(encoding="utf-8").splitlines()
             if re.search(r"\bGet-Content\b", ln) and not ln.lstrip().startswith("#")]
    assert reads and all("-Encoding UTF8" in ln for ln in reads), reads


def test_the_windows_script_is_plain_ascii():
    """Windows PowerShell 5.1 reads a script with no byte-order mark as the older Windows text format: any letter
    outside plain ASCII (a curly quote, a dash) could change what the script does."""
    PS1.read_bytes().decode("ascii")
