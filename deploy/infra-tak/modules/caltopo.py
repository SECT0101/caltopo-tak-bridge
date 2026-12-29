"""CalTopo TAK Bridge as an infra-TAK Marketplace module.

Keeps TAK showing what is on CalTopo (or SARTopo) maps, and sends TAK users' positions and the markers,
lines and areas they draw back to CalTopo. The application is a Docker Compose stack in its own git
repository, with two containers: the bridge, and its setup page. This module fetches that repository at a
pinned release (tag and commit), starts it, and publishes the setup page at caltopo.<fqdn> behind
Authentik, the way Node-RED is published. Update asks GitHub for the newest published release and installs
it, as infra-TAK's Remote Assist does; an admin can also install an update file by hand (Manual Update).
Authentik is the page's sign-in: like the console itself, Caddy adds a secret after Authentik let the visitor
through, and the page believes the Authentik user name only with it.
The page's own password is only for opening it on the server itself, past Caddy.

Upstream: https://github.com/SECT0101/caltopo-tak-bridge (GNU GPL version 3).

Nothing is opened in the firewall. The setup page listens on 127.0.0.1:8766 only, and Caddy reaches it
there. The bridge itself only connects out: to CalTopo, and to TAK Server's port 8089 (and the page's Icons
screen to TAK Server's web port, usually 8443, when it's used).
"""
import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import tarfile
import threading
import time

KEY = 'caltopo'
NAME = 'CalTopo Bridge'
REPO = 'https://github.com/SECT0101/caltopo-tak-bridge.git'
TAG = 'v1.0.3'
SHA = '91110b16afaa4827cbb8e4748a52b55c6c3a1413'  # the commit TAG points to
CHANNEL = 'release'           # the only update channel for now: GitHub's newest published release (not a pre-release)
GH_REPO = 'SECT0101/caltopo-tak-bridge'      # where Update and Check look for the newest release
RELEASE_TAG_RE = re.compile(r'^v(\d+\.\d+\.\d+)$')
VERSION_RE = re.compile(r'''(?m)^__version__\s*=\s*["'](\d+\.\d+\.\d+)["']\s*$''')
CHECK_TTL = 1800              # a check is remembered for 30 minutes, as infra-TAK's own release checks are
INSTALL_DIR = os.path.expanduser('~/caltopo-tak-bridge')
BUILT_FILE = os.path.join(INSTALL_DIR, '.built-commit')   # the commit the running containers were built from
UPLOADED_FILE = os.path.join(INSTALL_DIR, '.uploaded')   # which uploaded update file the code came from, if any
ICON = '/static/logos/caltopo-bridge-logo.png'             # this module's icon (the bridge's logo), in static/logos
MAX_UPLOAD = 50 * 1024 * 1024         # an update file is about 2.5 MB
MAX_UNPACKED = 200 * 1024 * 1024
MAX_FILES = 5000
PROJECT = 'caltopo-tak-bridge'        # fixed by "name:" in the upstream docker-compose.yml
BRIDGE = f'{PROJECT}-bridge-1'
PAGE = f'{PROJECT}-setup-1'
PAGE_PORT = 8766
DOCKER_NETS = '172.16.0.0/12'         # where Caddy's requests seem to come from, inside the containers
AUTHENTIK_SLUG = 'caltopo-bridge'
S_ENABLED, S_COMMIT, S_PAGE_PW, S_DOMAIN = 'caltopo_enabled', 'caltopo_commit_sha', 'caltopo_page_password', 'caltopo_domain'
S_PROXY_SECRET = 'caltopo_proxy_secret'   # what Caddy adds after Authentik's sign-in (64 hex characters)
SETTINGS_KEYS = [S_ENABLED, S_COMMIT, S_PAGE_PW, S_DOMAIN, S_PROXY_SECRET]

_update = {'running': False, 'complete': False, 'error': False, 'log': [], 'finished': None}
_update_lock = threading.Lock()
_release = {'ts': 0, 'release': None, 'why': ''}     # the last check of GitHub
_release_lock = threading.Lock()
_GIT_ENV = dict(os.environ, GIT_TERMINAL_PROMPT='0')  # never wait for a user name GitHub would ask for


def _plog(msg):
    try:
        from . import job_log
        job_log(KEY, msg)
    except Exception:  # noqa: BLE001 - logging must never stop a deploy
        print(f'[{KEY}] {msg}', flush=True)


# --- helpers ----------------------------------------------------------------------------------------

def _hash_password(pw):
    """The setup page's own password format (caltopo_tak_setup/auth.py): scrypt, N=2^14, r=8, p=1."""
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode('utf-8'), salt=salt, n=2 ** 14, r=8, p=1)
    return f'scrypt$16384$8$1${base64.b64encode(salt).decode()}${base64.b64encode(h).decode()}'


def _new_password():
    return secrets.token_urlsafe(18)          # 24 characters


def _git(*args, timeout=120):
    r = subprocess.run(['git', '-C', INSTALL_DIR, *args], capture_output=True, text=True, timeout=timeout,
                       env=_GIT_ENV)
    if r.returncode != 0:
        raise RuntimeError(f'git {args[0]} failed: {(r.stderr or r.stdout).strip()[:300]}')
    return r.stdout.strip()


def _head():
    try:
        return _git('rev-parse', 'HEAD', timeout=15)
    except Exception:  # noqa: BLE001
        return ''


def _built():
    """The commit the containers were last built from by a deploy or update that finished, or '' if none was
    recorded. HEAD moves before the build, so a build that failed leaves HEAD at the release over older containers."""
    try:
        with open(BUILT_FILE, encoding='utf-8') as fh:
            return fh.read().strip()
    except OSError:
        return ''


def _note_built(sha):
    try:
        tmp = BUILT_FILE + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            fh.write(sha + '\n')
        os.replace(tmp, BUILT_FILE)
    except OSError as e:          # only the page's "didn't finish" note depends on it
        _plog(f'Could not note the built commit in {BUILT_FILE}: {e}')


def _checkout_pin():
    """The pinned commit, and nothing else: anything else in the folder is put back as it was released."""
    if not os.path.isdir(os.path.join(INSTALL_DIR, '.git')):
        r = subprocess.run(['git', 'clone', '--depth=1', '--branch', TAG, REPO, INSTALL_DIR],
                           capture_output=True, text=True, timeout=300, env=_GIT_ENV)
        if r.returncode != 0:
            raise RuntimeError(f'could not fetch {REPO}: {(r.stderr or r.stdout).strip()[:300]}')
    if _head() != SHA:
        _git('fetch', '--depth=1', 'origin', SHA, timeout=300)
    _git('checkout', '-q', '--force', SHA)
    _git('clean', '-q', '-f', '-d')          # files an uploaded update file added; .env and .built-commit are kept
    if os.path.lexists(UPLOADED_FILE):
        os.remove(UPLOADED_FILE)
    if _head() != SHA:
        raise RuntimeError(f'the release commit is not {SHA[:7]}; refusing to run it')


# --- the newest release on GitHub ------------------------------------------------------------------------
# Copied from infra-TAK's Remote Assist (_remote_assist_latest_release and _remote_assist_checkout_release):
# the tag comes from github.com's /releases/latest redirect (then the API), it must be a plain vX.Y.Z, and the
# tag's own code must say the same version. The answer is remembered for CHECK_TTL; Check and Update ask again.

def _say(msg):
    """The console's own log (journalctl), as infra-TAK's release checks print: not the Deploy log."""
    print(f'[{KEY}] {msg}', flush=True)


def _version_tuple(v):
    m = re.fullmatch(r'(\d+)\.(\d+)\.(\d+)', (v or '').strip())
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)


def _code_version():
    """The version the code in INSTALL_DIR says it is (caltopo_tak_bridge/__init__.py), or ''."""
    try:
        with open(os.path.join(INSTALL_DIR, 'caltopo_tak_bridge', '__init__.py'), encoding='utf-8', errors='replace') as fh:
            m = VERSION_RE.search(fh.read(65536))
        return m.group(1) if m else ''
    except OSError:
        return ''


def _http_get(url, method='GET', timeout=8):
    """(final address after redirects, up to 64 KB of the body)."""
    import urllib.request
    req = urllib.request.Request(url, method=method, headers={'User-Agent': 'infra-TAK',
                                                              'Accept': 'application/vnd.github+json'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return str(r.geturl() or ''), (r.read(65536) if method != 'HEAD' else b'')


def _latest_tag():
    """The tag of the newest published release (pre-releases are not), or '' when GitHub has none to show."""
    import urllib.error
    import urllib.parse
    base = f'https://github.com/{GH_REPO}/releases/'
    try:
        final, _ = _http_get(base + 'latest', method='HEAD')
        if final.lower().startswith((base + 'tag/').lower()):
            return urllib.parse.unquote(final[len(base) + 4:].split('?', 1)[0].split('#', 1)[0])
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
    try:
        _, body = _http_get(f'https://api.github.com/repos/{GH_REPO}/releases/latest')
        return str((json.loads(body.decode('utf-8', 'replace')) or {}).get('tag_name') or '').strip()
    except urllib.error.HTTPError as e:
        if e.code == 404:           # no published release, or the repository is private
            return ''
        raise


def _tag_commit(tag):
    """The commit a tag points to, from git itself, or ''."""
    r = subprocess.run(['git', 'ls-remote', REPO, f'refs/tags/{tag}', f'refs/tags/{tag}^{{}}'],
                       capture_output=True, text=True, timeout=30, env=_GIT_ENV)
    refs = dict(reversed(line.split('\t', 1)) for line in r.stdout.splitlines() if '\t' in line)
    commit = refs.get(f'refs/tags/{tag}^{{}}') or refs.get(f'refs/tags/{tag}') or ''
    return commit if r.returncode == 0 and re.fullmatch(r'[0-9a-f]{40}', commit) else ''


def _latest_release(fresh=False):
    """The newest published release as {'tag', 'version', 'commit'}, or None (then _release['why'] says why:
    'no-release', 'unreachable' or 'bad-release'). Never raises."""
    now = time.time()
    with _release_lock:
        if not fresh and _release['ts'] and now - _release['ts'] < CHECK_TTL:
            return _release['release']
    release, why = None, 'unreachable'
    try:
        tag = _latest_tag()
        if not tag:
            why = 'no-release'
        elif not RELEASE_TAG_RE.fullmatch(tag):
            why = 'bad-release'
            _say(f'The newest release on GitHub is named {tag[:40]!r}, not vX.Y.Z, so it was not used')
        else:
            want = RELEASE_TAG_RE.fullmatch(tag).group(1)
            _, body = _http_get(f'https://raw.githubusercontent.com/{GH_REPO}/refs/tags/{tag}/caltopo_tak_bridge/__init__.py')
            m = VERSION_RE.search(body.decode('utf-8', 'replace'))
            commit = _tag_commit(tag)
            if not m or m.group(1) != want:
                why = 'bad-release'
                _say(f'Release {tag} says it is version {m.group(1) if m else "?"}, so it was not used')
            elif commit:
                release, why = {'tag': tag, 'version': want, 'commit': commit}, ''
    except Exception as e:  # noqa: BLE001 - a check that fails says so on the page; it never stops anything
        _say(f'Could not check GitHub for a newer release: {str(e)[:200]}')
    with _release_lock:
        _release.update({'ts': now, 'release': release, 'why': why})
    return release


def _why_no_release():
    return {'no-release': 'GitHub has no published CalTopo TAK Bridge release to show this server '
                          '(none is published yet, or the repository is private)',
            'bad-release': "the newest CalTopo TAK Bridge release on GitHub doesn't check out (its name and its "
                           "version disagree)",
            }.get(_release['why'], "this server couldn't reach GitHub")


def _checkout_release(rel):
    """The release's commit, and nothing else, as _checkout_pin does for the pinned one."""
    tag, commit = rel['tag'], rel['commit']
    _git('remote', 'set-url', 'origin', REPO, timeout=15)
    if _head() != commit:
        _git('fetch', '-q', '--depth=1', 'origin', f'+refs/tags/{tag}:refs/tags/{tag}', timeout=300)
        got = _git('rev-parse', '--verify', '-q', f'refs/tags/{tag}^{{commit}}', timeout=15)
        if got != commit:
            raise RuntimeError(f'{tag} fetched as commit {got[:7] or "?"}, but GitHub said {commit[:7]}')
    _git('checkout', '-q', '--force', commit)
    _git('clean', '-q', '-f', '-d')          # files an uploaded update file added; .env and .built-commit are kept
    if os.path.lexists(UPLOADED_FILE):
        os.remove(UPLOADED_FILE)
    if _head() != commit:
        raise RuntimeError(f'the code is not at {tag} ({commit[:7]}); refusing to run it')
    if _code_version() != rel['version']:
        raise RuntimeError(f'{tag} says it is version {_code_version() or "?"}; refusing to run it')


def _page_password(ctx):
    """The setup page's password, made once and saved in the console's settings before it is put to use. A deploy
    or update that fails partway (the containers already started with it) must not leave a password nobody has."""
    s = ctx['load_settings']()
    pw = s.get(S_PAGE_PW)
    if not pw:
        pw = _new_password()
        s[S_PAGE_PW] = pw
        ctx['save_settings'](s)
    return pw


def _proxy_secret(ctx):
    """The secret Caddy adds once Authentik let a visitor through, made once and saved in the console's settings
    (like the page password) before it is put to use. The page is only given its SHA-256."""
    s = ctx['load_settings']()
    secret = s.get(S_PROXY_SECRET) or ''
    if len(secret) != 64 or any(c not in '0123456789abcdef' for c in secret):
        secret = secrets.token_hex(32)
        s[S_PROXY_SECRET] = secret
        ctx['save_settings'](s)
    return secret


def _write_env(page_password, proxy_secret):
    """Settings the stack reads from .env (kept out of git upstream). Readable by the console user only."""
    text = (f'SETUP_TRUSTED_PROXIES={DOCKER_NETS}\n'
            f"SETUP_PASSWORD_HASH='{_hash_password(page_password)}'\n"
            f'SETUP_PROXY_AUTH_SHA256={hashlib.sha256(proxy_secret.encode()).hexdigest()}\n')
    path = os.path.join(INSTALL_DIR, '.env')
    tmp = path + '.tmp'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as fh:
        fh.write(text)
    os.replace(tmp, path)


def _compose_argv(*args):
    return ['docker', 'compose', '--project-directory', INSTALL_DIR, *args]


def _ok(result):
    """_broker_compose's answer, read leniently: a bool, a return code, (rc, output), or a CompletedProcess."""
    if isinstance(result, bool):
        return result
    if isinstance(result, int):
        return result == 0
    if isinstance(result, tuple) and result:
        return _ok(result[0])
    rc = getattr(result, 'returncode', None)
    return rc == 0 if rc is not None else bool(result)


def _output(result):
    """The end of what a compose command printed, when _broker_compose hands it back."""
    if isinstance(result, tuple) and len(result) > 1:
        out = result[1]
    else:
        out = (getattr(result, 'stdout', '') or '') + (getattr(result, 'stderr', '') or '')
    if isinstance(out, bytes):
        out = out.decode('utf-8', 'replace')
    return out.strip()[-1500:] if isinstance(out, str) else ''


def _compose(ctx, action, timeout, say=None):
    result = ctx['_broker_compose'](INSTALL_DIR, action, timeout=timeout)
    ok = _ok(result)
    if say and not ok:
        for line in _output(result).splitlines()[-15:]:
            say(f'  {line}')
    return ok


def _build_and_start(ctx, say=None):
    """Build from the newest Python image and Debian's newest security fixes (no cached layers, which would
    keep old ones), then start or replace the containers."""
    if not _compose(ctx, 'build --pull --no-cache', 900, say):
        raise RuntimeError('docker compose build failed')
    if not _compose(ctx, 'up -d', 300, say):
        raise RuntimeError('docker compose up failed')


def _state(ctx, container, fmt):
    # text=True as infra-TAK's own modules ask: without it probe_run hands back bytes, and b'healthy' != 'healthy'.
    try:
        r = ctx['probe_run'](['docker', 'inspect', '--format', fmt, container], capture_output=True, text=True,
                             timeout=8)
        return (getattr(r, 'stdout', '') or '').strip() if getattr(r, 'returncode', 1) == 0 else ''
    except Exception:  # noqa: BLE001
        return ''


def _wait_healthy(ctx, seconds=240):
    """Both containers have health checks: the bridge reports every few seconds, and the page answers /health."""
    end = time.time() + seconds
    while time.time() < end:
        states = [_state(ctx, c, '{{.State.Health.Status}}') for c in (BRIDGE, PAGE)]
        if states == ['healthy', 'healthy']:
            return True
        time.sleep(5)
    return False


def _not_healthy(ctx):
    """Why a deploy or update stopped: each container's health now, and where its own log is. The console's Logs
    card only shows once the bridge runs, so the log's place is named here."""
    states = [_state(ctx, c, '{{.State.Health.Status}}') or 'not found' for c in (BRIDGE, PAGE)]
    return RuntimeError(f'the containers did not become healthy in time (bridge: {states[0]}, setup page: '
                        f'{states[1]}). Their own logs: docker logs {BRIDGE}, and docker logs {PAGE}')


def _publish(ctx, settings):
    # generate_caddyfile() puts S_PROXY_SECRET after the Authentik check (app.py _caltopo_proxy_token), in the
    # Caddyfile or, where Caddy's secrets are kept out of it, in Caddy's own file, as it does the console's.
    ctx['generate_caddyfile'](settings)
    ctx['_caddy_reload'](plog=_plog)
    # Like the TAK Video Restreamer module: the Authentik app needs the server's domain and an
    # Authentik access key, and is skipped when either is missing.
    ensure = ctx.get('_ensure_authentik_caltopo_app')        # added to app.py with this module
    env = ctx.get('_get_authentik_env_value')
    fqdn = (settings.get('fqdn') or '').strip()
    ak_token = env and (env(settings, 'AUTHENTIK_TOKEN') or env(settings, 'AUTHENTIK_BOOTSTRAP_TOKEN'))
    if ensure and fqdn and ak_token:
        _plog('Setting up the sign-in in Authentik')
        if not ensure(fqdn, ak_token, plog=_plog, settings=settings):
            raise RuntimeError("the sign-in couldn't be set up in Authentik (the lines above say why)")
    else:
        _plog('Authentik is not set up here, so the Authentik sign-in was skipped')


# --- the module ---------------------------------------------------------------------------------------

def detect(ctx):
    try:
        s = ctx['load_settings']()
        running = _state(ctx, BRIDGE, '{{.State.Running}}') == 'true'
        installed = bool(s.get(S_ENABLED)) or running
        if running and not s.get(S_ENABLED):            # self-heal the flag
            s[S_ENABLED] = True
            ctx['save_settings'](s)
        return {'installed': installed, 'running': running}
    except Exception:  # noqa: BLE001 - detect must never raise
        return {'installed': False, 'running': False}


def deploy(ctx, job, params):
    try:
        if not SHA:
            raise RuntimeError('this module has no release pinned yet')
        _plog('Checking Docker')
        rc, version = ctx['_docker_probe']()
        if rc != 0:
            _plog('Docker is not installed: installing it')
            if not ctx['_install_docker_engine'](plog=_plog):
                raise RuntimeError('Docker could not be installed')
        _plog(f'Fetching CalTopo TAK Bridge {TAG} ({SHA[:7]})')
        _checkout_pin()
        page_pw = _page_password(ctx)
        _write_env(page_pw, _proxy_secret(ctx))
        _plog('Building and starting the containers (a few minutes)')
        _build_and_start(ctx, _plog)
        _plog('Waiting for both containers to report healthy')
        if not _wait_healthy(ctx):
            raise _not_healthy(ctx)
        _note_built(SHA)
        s = ctx['load_settings']()
        s.update({S_ENABLED: True, S_COMMIT: SHA[:7], S_PAGE_PW: page_pw})
        ctx['save_settings'](s)
        _plog('Publishing the setup page')
        _publish(ctx, s)
        _plog('Done. Open the setup page, sign in with your Authentik account, and follow its TAK and Maps screens.')
        job.update({'running': False, 'complete': True, 'error': False})
    except Exception as e:  # noqa: BLE001
        _plog(f'Deploy failed: {e}')
        job.update({'running': False, 'error': True})


def uninstall(ctx, job, params):
    """Idempotent. The settings volume (maps, certificates, saved CalTopo credential) is kept unless
    purge_data is set, so a re-deploy carries on where it left off."""
    steps = []
    purge = bool((params or {}).get('purge_data'))
    if os.path.isfile(os.path.join(INSTALL_DIR, 'docker-compose.yml')):
        _compose(ctx, 'down -v' if purge else 'down', 120)
        steps.append('Stopped and removed the containers' + (' and their settings volume' if purge else
                                                             ' (settings volume kept)'))
    if purge and os.path.isdir(INSTALL_DIR):
        shutil.rmtree(INSTALL_DIR, ignore_errors=True)
        steps.append(f'Removed {INSTALL_DIR}')
    s = ctx['load_settings']()
    for k in SETTINGS_KEYS:
        s.pop(k, None)
    ctx['save_settings'](s)
    steps.append('Cleared its settings')
    ctx['generate_caddyfile'](s)
    ctx['_caddy_reload']()
    steps.append('Removed caltopo.<fqdn> from Caddy')
    try:
        ctx['_deregister_authentik_proxy_app'](s, AUTHENTIK_SLUG, 'CalTopo Bridge Provider')
        steps.append('Removed its Authentik application')
    except Exception as e:  # noqa: BLE001
        steps.append(f'Authentik application not removed: {e}')
    return {'success': True, 'steps': steps}


def get_version_info(ctx, fresh=False):
    """What the cards and the page show: the version running, the newest release on GitHub, and whether Update has
    something to install. After an uploaded update file, 'uploaded' names it. fresh asks GitHub again now."""
    head = _head()
    built = _built()
    up = _uploaded()
    version = _code_version()
    code_commit = (up.get('commit') if up else head) or ''
    rel = _latest_release(fresh)
    newer = bool(rel and _version_tuple(rel['version']) > _version_tuple(version))
    other_build = bool(rel and rel['version'] == version and code_commit != rel['commit'])
    with _release_lock:
        checked, why = _release['ts'], _release['why']
    return {
        # The console's cards put their own "v" in front of a version, so it is given as "1.0.3".
        'version': version or code_commit[:7] or None,
        'commit': code_commit[:7],
        'channel': CHANNEL,
        'uploaded': {'file': up.get('file') or '', 'at': up.get('at')} if up else None,
        'unfinished_update': (built != _upload_id(up)) if up else bool(built and head and built != head),
        'latest': rel['version'] if rel else None,
        'latest_tag': rel['tag'] if rel else None,
        'latest_commit': rel['commit'][:7] if rel else None,
        'update_available': newer or other_build,
        'ahead': bool(rel and _version_tuple(version) > _version_tuple(rel['version'])),
        'checked_at': checked or None,
        'check_problem': None if rel else _why_no_release(),
    }


def _run_update(ctx):
    def say(msg):
        _update['log'].append(msg)
        _plog(msg)
    try:
        say('━━━ Step 1/5: Asking GitHub for the newest CalTopo TAK Bridge release ━━━')
        rel = _latest_release(fresh=True)
        if not rel:
            raise RuntimeError(f'{_why_no_release()}. Nothing was changed.')
        have = _code_version()
        if have and _version_tuple(have) > _version_tuple(rel['version']):
            raise RuntimeError(f'this server runs version {have}, which is newer than the newest release '
                               f'({rel["version"]}). Nothing was changed.')
        say(f'✓ The newest release is {rel["tag"]} (commit {rel["commit"][:7]})')
        say(f'━━━ Step 2/5: Fetching {rel["tag"]} ━━━')
        _checkout_release(rel)
        _write_env(_page_password(ctx), _proxy_secret(ctx))
        say(f'✓ The code is at {rel["tag"]} ({rel["commit"][:7]})')
        say('━━━ Step 3/5: Rebuilding and restarting the containers (a few minutes) ━━━')
        _build_and_start(ctx, say)
        say('✓ Rebuilt and restarted')
        say('━━━ Step 4/5: Waiting for both containers to report healthy ━━━')
        if not _wait_healthy(ctx):
            raise _not_healthy(ctx)
        _note_built(rel['commit'])
        say('✓ The bridge and its setup page are healthy')
        say('━━━ Step 5/5: Publishing the setup page ━━━')
        s = ctx['load_settings']()
        s[S_COMMIT] = rel['commit'][:7]
        ctx['save_settings'](s)
        _publish(ctx, s)          # a module from before the Authentik sign-in gets Caddy's half of it here
        say(f'✓ CalTopo Bridge updated to {rel["tag"]} ({rel["commit"][:7]})')
        _update.update({'running': False, 'complete': True, 'error': False, 'finished': time.time()})
    except Exception as e:  # noqa: BLE001
        say(f'✗ Update failed: {e}')
        _update.update({'running': False, 'complete': False, 'error': str(e) or True, 'finished': time.time()})


def _run_update_recorded(ctx):
    """_run_update, with its outcome recorded through infra-TAK's own record of module updates (as TAK Video
    Restreamer does), so the page can still say why an update failed after the console restarts."""
    start, finish = ctx.get('mod_result_start'), ctx.get('tracked_finish')
    if callable(start):
        with _release_lock:
            rel = _release['release']
        start(KEY, 'update', _code_version() or _head()[:7], (rel or {}).get('version') or 'newest release')
    exc = None
    try:
        _run_update(ctx)
    except Exception as e:  # noqa: BLE001 - _run_update catches its own; this is for the record only
        exc = e
        raise
    finally:
        if callable(finish):
            finish(KEY, _update, _update.get('log'), exc=exc)


# --- updating from an uploaded file ---------------------------------------------------------------------
# The manual update: the admin uploads the bridge's update file (the .tar.gz that git archive makes, such as a
# release's "Source code (tar.gz)" on GitHub), and it is put in place of the code and built, as Update does
# with the newest release. The bridge's settings live in its Docker volume, so they are kept.

KEEP = ('.git', '.env', '.built-commit')     # stays in INSTALL_DIR when an uploaded update file's code goes in
REQUIRED = ('docker-compose.yml', 'Dockerfile', 'requirements.lock', 'caltopo_tak_bridge/__init__.py',
            'caltopo_tak_setup/__init__.py')


def _uploaded():
    """What UPLOADED_FILE says about the code in INSTALL_DIR ({'file', 'sha256', 'commit', 'at'}), or None when
    the code came from git (Deploy or Update)."""
    try:
        with open(UPLOADED_FILE, encoding='utf-8') as fh:
            up = json.load(fh)
        return up if isinstance(up, dict) and up.get('sha256') else None
    except (OSError, ValueError):
        return None


def _upload_id(up):
    """What .built-commit holds once an uploaded update file's code is built: its commit, when the file says."""
    return up.get('commit') or 'upload-' + up['sha256'][:16]


def _check_update_file(tf):
    """Reads an uploaded update file through before anything in it is used. It must be the bridge's code in one
    folder, with only plain files and folders: no links, no names that climb out of the folder. Returns the
    folder's name, the entries, and the commit git archive wrote into it ('' if it has none)."""
    entries, top, total = [], None, 0
    for m in tf:
        if len(entries) >= MAX_FILES:
            raise ValueError(f'it has more than {MAX_FILES} files, so it is not a bridge update file')
        name = m.name.rstrip('/')
        parts = name.split('/')
        if name.startswith('/') or '\\' in name or any(p in ('', '.', '..') for p in parts):
            raise ValueError(f'it has a file name that points outside its folder ({name[:80]})')
        if not (m.isfile() or m.isdir()):
            raise ValueError(f'it has a link or a special file ({name[:80]}), which a bridge update file never has')
        if top is None:
            top = parts[0]
        if parts[0] != top or (len(parts) == 1 and not m.isdir()):
            raise ValueError('its files are not all in one folder, as they are in a bridge update file')
        if len(parts) > 1 and parts[1] in KEEP + ('.uploaded',):
            raise ValueError(f'it has {parts[1]} in it, which a bridge update file never has')
        total += m.size
        if total > MAX_UNPACKED:
            raise ValueError(f'it unpacks to more than {MAX_UNPACKED // 2 ** 20} MB, so it is not a bridge update file')
        entries.append(m)
    files = {m.name: m for m in entries if m.isfile()}
    missing = [r for r in REQUIRED if f'{top}/{r}' not in files]
    if missing:
        raise ValueError('it is not the CalTopo TAK Bridge (it has no ' + ', '.join(missing) + ')')
    compose = tf.extractfile(files[f'{top}/docker-compose.yml']).read(65536).decode('utf-8', 'replace')
    if not re.search(rf'(?m)^name:\s*{re.escape(PROJECT)}\s*$', compose):
        raise ValueError(f'its docker-compose.yml is not named {PROJECT}, as the bridge\'s is')
    commit = tf.pax_headers.get('comment', '')
    return top, entries, commit if re.fullmatch(r'[0-9a-f]{40}', commit) else ''


def _unpack(tf, entries, dest):
    """The checked entries, written under dest without the folder they came in (files 644, or 755 if executable)."""
    for m in entries:
        rel = m.name.rstrip('/').partition('/')[2]
        target = os.path.join(dest, *rel.split('/')) if rel else dest
        if m.isdir():
            os.makedirs(target, exist_ok=True)
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with tf.extractfile(m) as src, open(target, 'xb') as out:     # 'x': the same name twice is refused
            shutil.copyfileobj(src, out)
        os.chmod(target, 0o755 if m.mode & 0o111 else 0o644)


def _swap_in(new_dir, old_dir):
    """Moves the code in INSTALL_DIR (all but KEEP) to old_dir, and new_dir's into its place."""
    os.mkdir(old_dir)
    for name in os.listdir(INSTALL_DIR):
        if name not in KEEP:
            os.replace(os.path.join(INSTALL_DIR, name), os.path.join(old_dir, name))
    for name in os.listdir(new_dir):
        os.replace(os.path.join(new_dir, name), os.path.join(INSTALL_DIR, name))


def _swap_back(old_dir):
    """Puts the code _swap_in moved aside back in INSTALL_DIR."""
    for name in os.listdir(INSTALL_DIR):
        if name not in KEEP:
            path = os.path.join(INSTALL_DIR, name)
            if os.path.isdir(path) and not os.path.islink(path):
                shutil.rmtree(path)
            else:
                os.remove(path)
    for name in os.listdir(old_dir):
        os.replace(os.path.join(old_dir, name), os.path.join(INSTALL_DIR, name))
    os.rmdir(old_dir)


def _sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for block in iter(lambda: fh.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def _run_upload(ctx, path, filename):
    def say(msg):
        _update['log'].append(msg)
        _plog(msg)
    new_dir, old_dir = INSTALL_DIR + '.upload-new', INSTALL_DIR + '.upload-old'
    swapped = False
    try:
        say(f'━━━ Step 1/5: Checking the update file {filename} ━━━')
        try:
            with tarfile.open(path, 'r:gz') as tf:
                top, entries, commit = _check_update_file(tf)
                for d in (new_dir, old_dir):
                    shutil.rmtree(d, ignore_errors=True)
                os.mkdir(new_dir)
                _unpack(tf, entries, new_dir)
        except (tarfile.TarError, EOFError, OSError, ValueError) as e:
            raise RuntimeError(f'{filename} was not used: {e}') from None
        up = {'file': filename, 'sha256': _sha256(path), 'commit': commit, 'at': time.time()}
        say(f'✓ It is the CalTopo TAK Bridge ({len(entries)} files), '
            + (f'commit {commit[:7]}' if commit else "though the file doesn't say which commit"))
        say('━━━ Step 2/5: Putting the new code in place ━━━')
        _swap_in(new_dir, old_dir)
        swapped = True
        with open(UPLOADED_FILE, 'w', encoding='utf-8') as fh:
            json.dump(up, fh)
        _write_env(_page_password(ctx), _proxy_secret(ctx))
        say('✓ In place. The bridge\'s settings are in its Docker volume, so they stay as they are')
        say('━━━ Step 3/5: Building and restarting the containers (a few minutes) ━━━')
        if not _compose(ctx, 'build --pull --no-cache', 900, say):
            _swap_back(old_dir)
            swapped = False
            raise RuntimeError('docker compose build failed, so the code that was there is back in place')
        swapped = False
        shutil.rmtree(old_dir, ignore_errors=True)
        if not _compose(ctx, 'up -d', 300, say):
            raise RuntimeError('docker compose up failed')
        say('✓ Rebuilt and restarted')
        say('━━━ Step 4/5: Waiting for both containers to report healthy ━━━')
        if not _wait_healthy(ctx):
            raise _not_healthy(ctx)
        _note_built(_upload_id(up))
        say('✓ The bridge and its setup page are healthy')
        say('━━━ Step 5/5: Publishing the setup page ━━━')
        s = ctx['load_settings']()
        s[S_COMMIT] = commit[:7] or 'upload'
        ctx['save_settings'](s)
        _publish(ctx, s)
        say(f'✓ CalTopo Bridge updated from {filename}' + (f' ({commit[:7]})' if commit else ''))
        _update.update({'running': False, 'complete': True, 'error': False, 'finished': time.time()})
    except Exception as e:  # noqa: BLE001
        if swapped:
            try:
                _swap_back(old_dir)
                say('The code that was there is back in place')
            except Exception as e2:  # noqa: BLE001
                say(f'The code that was there could not be put back: {e2}. It is in {old_dir}')
        say(f'✗ Update failed: {e}')
        _update.update({'running': False, 'complete': False, 'error': str(e) or True, 'finished': time.time()})
    finally:
        shutil.rmtree(new_dir, ignore_errors=True)
        try:
            os.remove(path)
        except OSError:
            pass


def _run_upload_recorded(ctx, path, filename):
    """_run_upload, recorded in infra-TAK's record of module updates like Update."""
    start, finish = ctx.get('mod_result_start'), ctx.get('tracked_finish')
    if callable(start):
        start(KEY, 'update', _built()[:7] or _head()[:7], 'upload')
    exc = None
    try:
        _run_upload(ctx, path, filename)
    except Exception as e:  # noqa: BLE001 - _run_upload catches its own; this is for the record only
        exc = e
        raise
    finally:
        if callable(finish):
            finish(KEY, _update, _update.get('log'), exc=exc)


def _tak_host(ctx, settings):
    """The TAK Server address infra-TAK gives TAK clients (its Domains setting, takserver.<fqdn> by default), for the
    page's hint. '' when it can't be told."""
    try:
        return str(ctx['_get_service_domain'](settings, 'takserver') or '')
    except Exception:  # noqa: BLE001 - only a hint on the page
        return ''


def register(ctx):
    from flask import jsonify, request

    def status_view():
        s = ctx['load_settings']()
        return jsonify({
            'bridge': _state(ctx, BRIDGE, '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}'),
            'page': _state(ctx, PAGE, '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}'),
            'commit': s.get(S_COMMIT), 'version': get_version_info(ctx), 'tak_host': _tak_host(ctx, s),
        })

    def logs_view():
        lines = []
        for c in (BRIDGE, PAGE):
            try:
                r = ctx['probe_run'](['docker', 'logs', '--tail', '150', c], capture_output=True, text=True,
                                     errors='replace', timeout=15)
                out = (getattr(r, 'stdout', '') or '') + (getattr(r, 'stderr', '') or '')
                lines += [f'{c.rsplit("-", 2)[1]}: {ln}' for ln in out.splitlines()]
            except Exception as e:  # noqa: BLE001
                lines.append(f'{c}: logs could not be read: {e}')
        return jsonify({'lines': lines[-300:]})

    def update_view():
        # Only the console's own page sends JSON. A form posted from another web site can't, so it can't
        # start an update behind the admin's back.
        if not request.is_json:
            return jsonify({'started': False, 'error': 'Send this from the console page'}), 415
        with _update_lock:
            if _update['running']:
                return jsonify({'started': False, 'error': 'An update is already running'}), 409
            _update.update({'running': True, 'complete': False, 'error': False, 'log': [], 'finished': None})
        threading.Thread(target=_run_update_recorded, args=(ctx,), daemon=True, name='caltopo-update').start()
        return jsonify({'started': True})

    def upload_view():
        # The console's page adds this header. A form posted from another web site can't, so it can't start an
        # update behind the admin's back.
        if request.headers.get('X-CalTopo-Upload') != '1':
            return jsonify({'started': False, 'error': 'Send this from the console page'}), 400
        if not os.path.isfile(os.path.join(INSTALL_DIR, 'docker-compose.yml')):
            return jsonify({'started': False, 'error': 'Deploy CalTopo Bridge first'}), 409
        size = request.content_length
        if not size or size > MAX_UPLOAD + 65536:
            return jsonify({'started': False, 'error': f'An update file is at most {MAX_UPLOAD // 2 ** 20} MB'}), 413
        f = request.files.get('file')
        filename = os.path.basename((f.filename if f else '') or '')[-120:]
        if not filename.lower().endswith('.tar.gz'):
            return jsonify({'started': False, 'error': 'Choose the update file that ends in .tar.gz'}), 400
        with _update_lock:
            if _update['running']:
                return jsonify({'started': False, 'error': 'An update is already running'}), 409
            _update.update({'running': True, 'complete': False, 'error': False, 'log': [], 'finished': None})
        path = INSTALL_DIR + '.upload.tar.gz'
        try:
            f.save(path)
        except Exception as e:  # noqa: BLE001
            _update.update({'running': False, 'error': str(e) or True, 'finished': time.time(),
                            'log': [f'✗ The file could not be saved: {e}']})
            return jsonify({'started': False, 'error': f'The file could not be saved: {e}'}), 500
        threading.Thread(target=_run_upload_recorded, args=(ctx, path, filename), daemon=True,
                         name='caltopo-upload').start()
        return jsonify({'started': True})

    def version_view():
        # The page's Check button: asks GitHub again now, as Remote Assist's does.
        return jsonify(get_version_info(ctx, fresh=request.args.get('fresh') == '1'))

    def update_status_view():
        return jsonify({k: _update.get(k) for k in ('running', 'complete', 'error', 'finished')} | {'log': list(_update['log'])})

    from . import register_module
    register_module({
        'key': KEY,
        'name': NAME,
        'description': 'CalTopo and SARTopo maps in TAK, and TAK users and drawings in CalTopo',
        'icon': '\U0001F5FA',
        'icon_data': ICON,          # the cards show it beside the name (infra-TAK's icon_data slot, as Wazuh's)
        'route': '/caltopo',
        'template': 'caltopo.html',
        'priority': 16,
        'requires_modules': ['authentik'],
        'detect': detect,
        'deploy': deploy,
        'uninstall': uninstall,
        'control_map': {
            'start': lambda c: _compose_argv('up', '-d'),
            'stop': lambda c: _compose_argv('stop'),
            'restart': lambda c: _compose_argv('restart'),
        },
        'extra_routes': [
            {'url': '/api/caltopo/status', 'methods': ['GET'], 'endpoint': 'caltopo_status', 'view': status_view},
            {'url': '/api/caltopo/logs', 'methods': ['GET'], 'endpoint': 'caltopo_logs', 'view': logs_view},
            {'url': '/api/caltopo/update', 'methods': ['POST'], 'endpoint': 'caltopo_update', 'view': update_view},
            {'url': '/api/caltopo/version', 'methods': ['GET'], 'endpoint': 'caltopo_version', 'view': version_view},
            {'url': '/api/caltopo/update-status', 'methods': ['GET'], 'endpoint': 'caltopo_update_status',
             'view': update_status_view},
            {'url': '/api/caltopo/upload', 'methods': ['POST'], 'endpoint': 'caltopo_upload', 'view': upload_view},
        ],
        'ports': [],
        'service_units': [],
        'settings_keys': SETTINGS_KEYS,
    })
