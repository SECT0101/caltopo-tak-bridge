"""The thirty-fourth review: last review's new code read again, and what a new Windows user downloads today."""
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PS1 = ROOT / "deploy" / "windows" / "CaltopoBridge.ps1"


@pytest.mark.skipif(os.name == "nt", reason="uses SIGTERM to stop the bridge")
def test_a_lock_file_that_cant_be_opened_doesnt_stop_the_bridge(tmp_path):
    """The check for a second bridge (last review) ended the bridge with a Python error when its lock file
    couldn't be opened, in a folder it can't write to or where something else has that name. Before that
    check the bridge ran in such a folder, so it still does, and says it can't check."""
    cfg = tmp_path / "config.yaml"
    shutil.copy(ROOT / "config.example.yaml", cfg)        # no TAK Server yet: it waits for its settings
    (tmp_path / "bridge.lock").mkdir()                    # can't be opened as a file
    p = subprocess.Popen([sys.executable, "-m", "caltopo_tak_bridge", "run", "-c", str(cfg)], cwd=ROOT,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        time.sleep(4)
        running = p.poll() is None
    finally:
        p.terminate()
        _, err = p.communicate(timeout=10)
    assert running, err
    assert "can't check that no other bridge is running" in err and "Traceback" not in err


def test_the_windows_steps_name_the_python_download_that_works():
    """python.org now offers the Python install manager first. It puts Python in the user's own folders, which
    -Setup rightly refuses, and it has no "Install for all users" box, so the old steps couldn't be followed."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    script = PS1.read_text(encoding="utf-8")
    for text in (readme, script):
        assert "Windows installer (64-bit)" in text and "install manager" in text
