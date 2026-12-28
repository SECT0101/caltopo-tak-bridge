"""The twenty-ninth review: the README promises Python 3.11 or newer, and two things only worked on newer ones."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from caltopo_tak_bridge import __main__ as cli

ROOT = Path(__file__).resolve().parent.parent


def test_every_file_is_valid_python_3_11():
    """Before: the setup page's Maps screen used a backslash inside an f-string's braces, which Python 3.11 refuses,
    so on Python 3.11 the setup page didn't start at all. The rule is checked here on any Python, by looking for
    backslashes inside the {...} parts of every f-string."""
    import ast
    bad = []
    for path in [*ROOT.glob("caltopo_tak_bridge/*.py"), *ROOT.glob("caltopo_tak_setup/*.py"),
                 *ROOT.glob("deploy/infra-tak/modules/*.py")]:
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.FormattedValue):
                part = ast.get_source_segment(text, node.value) or ""
                if "\\" in part:
                    bad.append(f"{path.name}:{node.lineno}: {lines[node.lineno - 1].strip()[:80]}")
    assert not bad, bad


def test_print_cot_and_set_secret_take_their_name_after_dash_c(tmp_path, capsys):
    """Before: on Python 3.11 and early 3.12, "print-cot -c config.yaml map.json" (the order the README uses) stopped
    with "unrecognized arguments"."""
    (tmp_path / "config.yaml").write_text("tak:\n  host: tak.example.org\nmaps: []\n", encoding="utf-8")
    cfg_path = str(tmp_path / "config.yaml")
    assert cli.main(["print-cot", "-c", cfg_path, str(tmp_path / "missing.json")]) == 1
    assert "Couldn't read" in capsys.readouterr().err
    assert cli.main(["print-cot", str(tmp_path / "missing.json"), "-c", cfg_path]) == 1


def test_python_3_11_if_installed():
    """Where Python 3.11 is on this computer, every file must also compile with it."""
    exe = shutil.which("python3.11")
    if not exe or sys.version_info[:2] == (3, 11):
        pytest.skip("Python 3.11 isn't installed here, or this already is Python 3.11")
    r = subprocess.run([exe, "-c", "import ast, pathlib, sys\n"
                        "for p in sys.argv[1:]: compile(pathlib.Path(p).read_text(encoding='utf-8'), p, 'exec')",
                        *map(str, [*ROOT.glob("caltopo_tak_bridge/*.py"), *ROOT.glob("caltopo_tak_setup/*.py")])],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
