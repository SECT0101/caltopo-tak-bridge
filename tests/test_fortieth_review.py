"""The fortieth review: the README's Docker restore steps, and what it found after that."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_the_readme_says_how_to_put_a_docker_backup_back():
    """The README showed how to back up the Docker settings but not how to put a backup back. The restore runs
    with --no-deps while the bridge is stopped: without it, "docker compose run setup" starts the bridge too, and
    the bridge would be running while its files are replaced."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    backup = "docker compose run --rm -T --entrypoint tar setup czf - -C /config . > caltopo-backup.tgz"
    restore = "docker compose run --rm --no-deps -T --entrypoint tar setup xzf - -C /config < caltopo-backup.tgz"
    assert backup in readme and restore in readme
    line = next(ln for ln in readme.splitlines() if restore in ln)
    assert line.index("docker compose stop") < line.index(restore) < line.index("docker compose up -d`")


def test_the_caddy_examples_pass_the_page_its_own_web_address():
    """Since version 2.11, Caddy sends the upstream's address (127.0.0.1:8766) as the Host of a request it passes
    to an https:// address. The page then saw its own sign-in form, posted from caltopo.<domain>, arrive at
    127.0.0.1:8766 and refused it as a form from another web site. Found on a real infra-TAK server; checked
    with Caddy 2.11.9: refused without the line, accepted with it."""
    for name in ("README.md", "deploy/infra-tak/README.md"):
        lines = (ROOT / name).read_text(encoding="utf-8").splitlines()
        starts = [i for i, ln in enumerate(lines) if "reverse_proxy https://127.0.0.1:8766 {" in ln]
        assert starts, name
        for i in starts:
            block = []
            for ln in lines[i + 1:]:
                if ln.strip() == "}" and len(ln) - len(ln.lstrip()) == len(lines[i]) - len(lines[i].lstrip()):
                    break
                block.append(ln.strip())
            assert "header_up Host {hostport}" in block, f"{name}, line {i + 1}"
