"""What the infra-TAK page tells people: the TAK Server address it suggests is the one infra-TAK gives TAK clients,
and the update file it names (a release's Source code (tar.gz) on GitHub) is one the Manual Update takes."""
import importlib.util
import io
import re
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAGE = (ROOT / "deploy" / "infra-tak" / "templates" / "caltopo.html").read_text(encoding="utf-8")


def _module():
    spec = importlib.util.spec_from_file_location("caltopo_module_wording", ROOT / "deploy" / "infra-tak" / "modules" / "caltopo.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_tak_server_hint_is_infra_taks_own_address_for_tak_clients():
    mod = _module()
    seen = []

    def domain(settings, key):
        seen.append(key)
        return "tak.example.org" if settings.get("takserver_domain") else f"takserver.{settings['fqdn']}"
    assert mod._tak_host({"_get_service_domain": domain}, {"fqdn": "example.org"}) == "takserver.example.org"
    assert mod._tak_host({"_get_service_domain": domain}, {"fqdn": "example.org", "takserver_domain": "x"}) == "tak.example.org"
    assert seen == ["takserver", "takserver"]
    assert mod._tak_host({}, {"fqdn": "example.org"}) == ""          # an older console: no hint rather than a wrong one
    # The page starts with infra-TAK's default and takes the console's answer when the status comes back.
    assert "{{ 'takserver.' ~ fqdn if fqdn else 'your TAK Server' }}" in PAGE
    assert "if(host && d.tak_host) host.textContent = d.tak_host;" in PAGE


def test_a_releases_source_code_file_from_github_is_taken_as_an_update_file(tmp_path):
    """GitHub names the folder <repository>-<version> and writes the commit into the file, as git archive does."""
    mod = _module()
    commit = "5" * 40
    path = tmp_path / "caltopo-tak-bridge-1.0.0.tar.gz"
    top = "caltopo-tak-bridge-1.0.0"
    files = {"docker-compose.yml": b"name: caltopo-tak-bridge\nservices: {}\n", "Dockerfile": b"FROM python\n",
             "requirements.lock": b"x==1\n", "caltopo_tak_bridge/__init__.py": b'__version__ = "1.0.0"\n',
             "caltopo_tak_setup/__init__.py": b""}
    with tarfile.open(path, "w:gz", format=tarfile.PAX_FORMAT, pax_headers={"comment": commit}) as tf:
        d = tarfile.TarInfo(top)
        d.type, d.mode = tarfile.DIRTYPE, 0o775
        tf.addfile(d)
        for name, data in files.items():
            ti = tarfile.TarInfo(f"{top}/{name}")
            ti.size, ti.mode = len(data), 0o664
            tf.addfile(ti, io.BytesIO(data))
    with tarfile.open(path, "r:gz") as tf:
        got_top, entries, got_commit = mod._check_update_file(tf)
    assert (got_top, got_commit) == (top, commit) and len(entries) == len(files) + 1
    assert "such as the Source code (tar.gz) file on a release's GitHub page" in PAGE


def test_the_status_line_reads_as_words_not_dockers_own():
    assert "'running healthy'" not in PAGE
    assert re.search(r"healthy: ' and healthy', unhealthy: ' but not healthy', starting: ', still starting up'", PAGE)
    assert "{exited: 'stopped', created: 'not started'}" in PAGE
