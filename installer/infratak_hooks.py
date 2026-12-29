#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""The lines infra-TAK's app.py needs for the CalTopo Bridge module.

    python3 infratak_hooks.py apply|remove|state <app.py> [<result>]
    python3 infratak_hooks.py start <app.py>

infra-TAK's modules guide (docs/MODULE-DEVELOPMENT.md) names what a module needs in app.py itself: its Marketplace card,
its sidebar entry, its web address, its sign-in, its version, its page and its place in the full uninstall. This adds
them as blocks between marker lines, so they can be found and taken out again, and other modules' lines don't matter.
Each block goes in front of one line infra-TAK already has. If one of those lines isn't there exactly once, or a
helper the module uses is gone or is called in another way, nothing is written.

state prints "in", "out", "old" (an older version's lines) or "built-in" (infra-TAK has the module itself).
start runs before each start of the console, and puts the lines back after an infra-TAK update took them out.
"""
import ast
import builtins
import hashlib
import json
import os
import re
import subprocess
import sys
import time

NAME, KEY, LOGO = 'CalTopo Bridge', 'caltopo', 'caltopo-bridge-logo.png'
REPO_LINE = "REPO = 'https://github.com/SECT0101/caltopo-tak-bridge.git'"          # in our own modules/caltopo.py
VERSION = '3'                     # of this file: a new one gets a fresh try on the same infra-TAK
BEGIN, END = f'# >>> {NAME} (Marketplace module)', f'# <<< {NAME}'

# (the function the line is in, or None for the file's own level; the line the block goes in front of; the block)
HOOKS = [
    ('_detect_modules_uncached', "    modules['netbird'] = {", '''
    # CalTopo Bridge — registry-resident (modules/caltopo.py). Two Docker containers (the bridge and its
    # setup page); the setup page is served on caltopo.<fqdn> behind Authentik.
    _ct_desc = mod_registry.MODULES.get('caltopo')
    if _ct_desc:
        try:
            _ct_state = _ct_desc['detect'](mod_registry.get_ctx())
        except Exception:
            _ct_state = {}
        modules['caltopo'] = {'name': _ct_desc['name'],
            'installed': bool(_ct_state.get('installed')), 'running': bool(_ct_state.get('running')),
            'description': _ct_desc['description'], 'icon': _ct_desc['icon'],
            'icon_url': _ct_desc.get('icon_url'), 'icon_data': _ct_desc.get('icon_data'),
            'route': _ct_desc['route'], 'priority': _ct_desc['priority'], 'conflicts': [],
            'requires_modules': list(_ct_desc.get('requires_modules') or [])}
'''),
    ('render_sidebar', "    nr = modules.get('nodered', {})", r'''
    ctm = modules.get('caltopo', {})
    if ctm.get('installed'):
        _ct_img = ctm.get('icon_data')
        _ct_icon = (f'<img src="{html.escape(_ct_img)}" alt="" class="nav-icon" style="height:22px;width:22px;object-fit:contain;display:block">'
                    if _ct_img else '<span class="nav-icon" style="font-size:22px;line-height:1;display:block">\U0001F5FA</span>')
        parts.append(link('/caltopo', _ct_icon + '<span>CalTopo Bridge</span>', 'CalTopo Bridge'))
'''),
    ('generate_caddyfile', "    atlas_mod = modules.get('atlas', {})", '''
    ct_mod = modules.get('caltopo', {})
    if ct_mod.get('installed'):
        # CalTopo Bridge setup page (modules/caltopo.py). Authentik is its sign-in, as for ATLAS: forward_auth
        # hands it X-Authentik-Username, and X-Caltopo-Proxy-Auth, added only AFTER forward_auth passed, is
        # what proves Caddy set that name (the page checks the secret's SHA-256, kept in its .env). Both are
        # stripped from the client first. The page serves HTTPS on loopback with a certificate it made for
        # itself, so Caddy skips the check of that certificate (same server). `header_up Host` passes the page
        # its own web address: Caddy 2.11 sends the upstream's address instead for an https:// upstream, and
        # the page then refuses its own forms. Without Authentik the host answers 503: never published bare.
        ct_host = sd.get('caltopo') or _get_service_domain(settings, 'caltopo')
        ct_token = _caltopo_proxy_token(settings) if ak else ''
        lines.append("# CalTopo Bridge setup page")
        lines.append(f"{ct_host} {{")
        if ak:
            lines.append("    route {")
            lines.append(f"        {_CADDY_STRIP_AUTHENTIK_HEADERS}")
            lines.append("        request_header -X-Caltopo-Proxy-Auth")
            _emit_outpost_callback_rescue(f"{_pub_url(ct_host, settings)}/")
            lines.append(f"        reverse_proxy /outpost.goauthentik.io/* {ak_up}")
            lines.extend(_caddy_forward_auth_lines(ak_up, "        ", 'X-Authentik-Username', app=_fa_app(ct_host)))
            if ct_token:
                lines.append(f"        request_header X-Caltopo-Proxy-Auth {ct_token}")
            lines.append("        reverse_proxy https://127.0.0.1:8766 {")
            lines.append("            header_up Host {hostport}")
            lines.append("            transport http {")
            lines.append("                tls_insecure_skip_verify")
            lines.append("            }")
            lines.append("        }")
            lines.append("    }")
        else:
            lines.append('    respond "The CalTopo Bridge setup page needs Authentik in front of it." 503')
        lines.append("}")
        lines.append("")
        _emit_alias_redirect(_get_service_alias(settings, 'caltopo'), ct_host)
'''),
    ('get_all_module_versions', "    if modules.get('fail2ban', {}).get('installed'):", '''
    if modules.get('caltopo', {}).get('installed'):
        _set('caltopo', lambda: mod_registry.caltopo.get_version_info(mod_registry.get_ctx()))
'''),
    ('run_full_uninstall', '        # 1c. TAK Simulator', '''
        # CalTopo Bridge (modules/caltopo.py): registry uninstall path.
        plog("━━━ CalTopo Bridge ━━━")
        try:
            if mod_registry.MODULES.get('caltopo'):
                mod_registry.uninstall_module('caltopo', log_fn=plog)
        except Exception as e:
            plog(f"⚠ CalTopo Bridge removal error (non-fatal): {e}")
        plog("✓ CalTopo Bridge removed")
'''),
    (None, '_registry_loaded = mod_registry.load_all(_MODULE_CTX)', '''
SERVICE_DOMAIN_DEFAULTS['caltopo'] = 'caltopo'
_CADDY_PROXY_AUTH_FILES['caltopo'] = 'infratak-proxy-auth-caltopo'


def _caltopo_proxy_token(settings):
    """What generate_caddyfile() writes after `X-Caltopo-Proxy-Auth` on the CalTopo Bridge's site, or ''
    when Caddy must not send the header (the page then asks for its own password).

    The value is the module's `caltopo_proxy_secret` (modules/caltopo.py); the page holds only its SHA-256.
    On the private layout the Caddyfile holds `{file.<path>}`, and the value file is written here, before
    the Caddyfile that names it is loaded, as `_atlas_device_proxy_token` does. So a box moved to the
    private layout after the module was deployed gets the file too."""
    value = ((settings or {}).get('caltopo_proxy_secret') or '').strip()
    if not _PROXY_AUTH_VALUE_RE.match(value):
        return ''
    try:
        if not _caddy_private():
            return value
        if _caddy_read_proxy_auth_file('caltopo') != value:
            _caddy_write_proxy_auth_file('caltopo', value)
            if _caddy_read_proxy_auth_file('caltopo') != value:
                raise RuntimeError('the value file does not hold the value after the write')
        return _caddy_proxy_auth_token('caltopo', value)
    except Exception as e:
        print('Caddy: CalTopo Bridge sign-in header NOT sent, its value file could not be set up (%s)'
              % str(e)[:160], flush=True)
        return ''


def _ensure_authentik_caltopo_app(fqdn, ak_token, plog=None, flow_pk=None, inv_flow_pk=None, settings=None):
    """CalTopo Bridge proxy provider + application in Authentik, added to the embedded outpost. Same pattern
    as MeshRelay; Caddy forward_auth protects the setup page host. Then the access policies, as Node-RED's
    does, so the new application is for admins from the start."""
    if not fqdn or not ak_token:
        return False
    def log(msg):
        if plog:
            plog(msg)
    import urllib.request as _urlreq
    _ak_headers = {'Authorization': f'Bearer {ak_token}', 'Content-Type': 'application/json'}
    _ak_url = _get_authentik_api_url(settings) if settings else 'http://127.0.0.1:9090'
    try:
        if not flow_pk or not inv_flow_pk:
            req = _urlreq.Request(f'{_ak_url}/api/v3/flows/instances/?designation=authorization&ordering=slug', headers=_ak_headers)
            flows = json.loads(_urlreq.urlopen(req, timeout=10).read().decode())['results']
            flow_pk = next((f['pk'] for f in flows if 'implicit' in f.get('slug', '')), flows[0]['pk'] if flows else None)
            req = _urlreq.Request(f'{_ak_url}/api/v3/flows/instances/?designation=invalidation', headers=_ak_headers)
            inv_flows = json.loads(_urlreq.urlopen(req, timeout=10).read().decode())['results']
            inv_flow_pk = next((f['pk'] for f in inv_flows if 'provider' not in f.get('slug', '')), inv_flows[0]['pk'] if inv_flows else None)
        if not flow_pk or not inv_flow_pk:
            log("  ⚠ No authorization/invalidation flow — skipping the CalTopo Bridge proxy provider")
            return False
        host = f'https://{_pub_hostport(_get_service_domain(settings, "caltopo") if settings else f"caltopo.{fqdn}")}'
        cookie = f'.{fqdn.split(":")[0]}'
        provider_pk = None
        try:
            req = _urlreq.Request(f'{_ak_url}/api/v3/providers/proxy/',
                data=json.dumps({'name': 'CalTopo Bridge Provider', 'authorization_flow': flow_pk,
                    'invalidation_flow': inv_flow_pk, 'external_host': host, 'mode': 'forward_single',
                    'access_token_validity': _PROXY_SESSION_VALIDITY, 'cookie_domain': cookie}).encode(),
                headers=_ak_headers, method='POST')
            provider_pk = json.loads(_urlreq.urlopen(req, timeout=10).read().decode())['pk']
            log("  ✓ Proxy provider created")
        except Exception as e:
            if getattr(e, 'code', None) != 400:
                raise
            req = _urlreq.Request(f'{_ak_url}/api/v3/providers/proxy/?search=CalTopo%20Bridge%20Provider', headers=_ak_headers)
            results = [p for p in json.loads(_urlreq.urlopen(req, timeout=10).read().decode())['results']
                       if p.get('name') == 'CalTopo Bridge Provider']
            if results:
                provider_pk = results[0]['pk']
                # Authentik 2026.8.5 refuses a partial update without `mode` (ops #708), as for MeshRelay.
                req = _urlreq.Request(f'{_ak_url}/api/v3/providers/proxy/{provider_pk}/',
                    data=json.dumps({'name': 'CalTopo Bridge Provider', 'authorization_flow': flow_pk,
                        'invalidation_flow': inv_flow_pk, 'mode': 'forward_single',
                        'access_token_validity': _proxy_session_validity_to_write(
                            results[0].get('access_token_validity')),
                        'external_host': host, 'cookie_domain': cookie}).encode(),
                    headers=_ak_headers, method='PATCH')
                _urlreq.urlopen(req, timeout=10)
                log("  ✓ Proxy provider already exists (external_host updated)")
        if not provider_pk:
            log("  ⚠ Could not create or find the CalTopo Bridge proxy provider")
            return False
        try:
            req = _urlreq.Request(f'{_ak_url}/api/v3/core/applications/',
                data=json.dumps({'name': 'CalTopo Bridge', 'slug': 'caltopo-bridge',
                    'provider': provider_pk, 'open_in_new_tab': True}).encode(),
                headers=_ak_headers, method='POST')
            app_pk = json.loads(_urlreq.urlopen(req, timeout=10).read().decode())['pk']
            log("  ✓ Application 'CalTopo Bridge' created")
        except Exception as e:
            if getattr(e, 'code', None) != 400:
                raise
            req = _urlreq.Request(f'{_ak_url}/api/v3/core/applications/caltopo-bridge/',
                data=json.dumps({'provider': provider_pk}).encode(), headers=_ak_headers, method='PATCH')
            app_pk = json.loads(_urlreq.urlopen(req, timeout=10).read().decode())['pk']
            log("  ✓ Application 'CalTopo Bridge' updated")
        # An application with no policy is open to every Authentik user, TAK users included. So the admins-only
        # policy goes on first, and the site is only given to the outpost once it is seen to be there.
        _ensure_app_access_policies(_ak_url, _ak_headers, plog=log)
        req = _urlreq.Request(f'{_ak_url}/api/v3/policies/bindings/?target={app_pk}&page_size=100', headers=_ak_headers)
        if not any(b.get('enabled') and (b.get('policy_obj') or {}).get('name') == 'Allow authentik Admins'
                   for b in json.loads(_urlreq.urlopen(req, timeout=10).read().decode())['results']):
            log("  ✗ The CalTopo Bridge could not be restricted to authentik Admins, so its sign-in was not turned on")
            return False
        _outpost_add_providers_safe(_ak_url, _ak_headers, [provider_pk], plog=log)
        return True
    except Exception as e:
        log(f"  ⚠ Forward auth setup error: {str(e)[:100]}")
        return False


@app.route('/caltopo')
@login_required
def caltopo_page():
    """CalTopo Bridge page (modules/caltopo.py)."""
    from flask import abort, make_response
    if not mod_registry.MODULES.get('caltopo'):
        abort(404)
    settings = load_settings()
    modules = detect_modules()
    state = modules.get('caltopo', {})
    host = _get_service_domain(settings, 'caltopo')
    _job = mod_registry.job_state('caltopo')
    vinfo = mod_registry.caltopo.get_version_info(mod_registry.get_ctx()) if state.get('installed') else {}
    r = make_response(render_template('caltopo.html', settings=settings, modules=modules, caltopo=state,
                                      caltopo_url=(f'https://{_pub_hostport(host)}' if host else ''),
                                      caltopo_vinfo=vinfo,
                                      caltopo_page_pass=settings.get('caltopo_page_password', ''),
                                      fqdn=settings.get('fqdn', ''),
                                      deploying=_job.get('running', False), version=VERSION))
    r.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate'
    return r


_MODULE_CTX['_ensure_authentik_caltopo_app'] = _ensure_authentik_caltopo_app
'''),
]


OURS = re.compile(r'(?m)^[ ]*%s\n(?:.*\n)*?[ ]*%s\n' % (re.escape(BEGIN), re.escape(END)))


class DoesNotFit(SystemExit):
    """infra-TAK's code changed in a place this module needs."""


def marked(line, block):
    indent = line[:len(line) - len(line.lstrip())]
    return f'{indent}{BEGIN}{block}{indent}{END}\n'


def remove(text):
    return OURS.sub('', text)


def current(text):
    """Whether these very blocks are in the file already."""
    return sorted(OURS.findall(text)) == sorted(marked(line, block) for _, line, block in HOOKS)


def built_in(text):
    """Whether infra-TAK itself has this module, so nothing of ours belongs in it."""
    return f"@app.route('/{KEY}')" in remove(text)


def apply(text):
    if current(text):
        return text
    text = remove(text)
    if BEGIN in text or END in text:
        raise DoesNotFit('app.py has only half of this module\'s lines in it')
    for function, line, block in HOOKS:
        start, stop = 0, len(text)
        if function:
            m = re.search(r'(?m)^def %s\(' % function, text)
            if not m:
                raise DoesNotFit(f'app.py has no {function}()')
            start = m.end()
            after = re.search(r'(?m)^\S', text[text.index('\n', start) + 1:])
            stop = text.index('\n', start) + 1 + after.start() if after else stop
        found = [m.start() for m in re.finditer(r'(?m)^' + re.escape(line), text[start:stop])]
        if len(found) != 1:
            raise DoesNotFit(f'app.py has the line "{line.strip()}" {len(found)} times{" in " + function if function else ""}')
        at = start + found[0]
        text = text[:at] + marked(line, block) + text[at:]
    return text


# --- do the lines still fit what infra-TAK's code offers? ------------------------------------------------

FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _names(nodes):
    """The names these statements make, not looking inside functions and classes."""
    out, todo = set(), list(nodes)
    while todo:
        n = todo.pop()
        if isinstance(n, FUNCS + (ast.ClassDef,)):
            out.add(n.name)
            continue
        if isinstance(n, ast.Lambda):
            continue
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
            out.add(n.id)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            out.update((a.asname or a.name).split('.')[0] for a in n.names)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            out.add(n.name)
        todo.extend(ast.iter_child_nodes(n))
    return out


def _args(f):
    a = f.args
    return {x.arg for x in a.posonlyargs + a.args + a.kwonlyargs + [y for y in (a.vararg, a.kwarg) if y]}


def _takes(f, call):
    """Whether the function f can be called the way this call does it."""
    a = f.args
    if any(isinstance(x, ast.Starred) for x in call.args) or any(k.arg is None for k in call.keywords):
        return True
    pos = [x.arg for x in a.posonlyargs + a.args]
    named = {k.arg for k in call.keywords}
    if len(call.args) > len(pos) and not a.vararg:
        return False
    if named - set(pos) - {x.arg for x in a.kwonlyargs} and not a.kwarg:
        return False
    need = set(pos[len(call.args):len(pos) - len(a.defaults)])
    need |= {x.arg for x, d in zip(a.kwonlyargs, a.kw_defaults) if d is None}
    return not need - named


def check(text, folder):
    """Stops if a name, a helper or a way of calling one that this module needs isn't in infra-TAK's code. text is
    app.py with the lines in it, and folder is infra-TAK's folder."""
    def parse(src, name):
        try:
            return ast.parse(src)
        except SyntaxError as e:
            raise DoesNotFit(f'{name} would not read as Python (line {e.lineno})')
    app = parse(text, 'app.py')
    with open(os.path.join(folder, 'modules', '__init__.py'), encoding='utf-8') as fh:
        registry = _names(parse(fh.read(), 'modules/__init__.py').body)
    top = _names(app.body)
    # `global` names set inside a function are the file's own too
    top |= {x for n in ast.walk(app) if isinstance(n, ast.Global) for x in n.names}
    helpers = {n.name: n for n in app.body if isinstance(n, FUNCS)}
    ours, at = [], 0
    for m in OURS.finditer(text):
        first = text.count('\n', 0, m.start()) + 1
        ours.append((first, first + m.group(0).count('\n')))

    def missing(what):
        raise DoesNotFit(f"infra-TAK's code no longer has {what}, which this module needs")

    def look(node, known, near, inside):
        """Goes through the code, and checks what is on our lines."""
        if isinstance(node, FUNCS + (ast.Lambda,)):
            body = node.body if isinstance(node.body, list) else [node.body]
            known = known | _args(node) | _names(body)
            near = {**near, **{n.name: n for n in ast.walk(node) if isinstance(n, FUNCS) and n is not node}}
        mine = inside or any(a <= getattr(node, 'lineno', 0) <= b for a, b in ours)
        if mine:
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id not in known \
                    and not hasattr(builtins, node.id):
                missing(node.id)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                f = near.get(node.func.id) or helpers.get(node.func.id)
                if f and not _takes(f, node):
                    raise DoesNotFit(f"infra-TAK's {f.name}() is called in another way now")
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == 'mod_registry' \
                    and node.attr not in registry and node.attr != KEY:
                missing(f'modules.{node.attr}')
        for child in ast.iter_child_nodes(node):
            look(child, known, near, mine)

    for node in app.body:
        end = getattr(node, 'end_lineno', 0)
        if any(node.lineno <= b and end >= a for a, b in ours):
            look(node, top, {}, False)
    # what the module itself takes from infra-TAK
    ctx = {k.value for n in ast.walk(app) if isinstance(n, ast.Assign)
           and any(isinstance(t, ast.Name) and t.id == '_MODULE_CTX' for t in n.targets) and isinstance(n.value, ast.Dict)
           for k in n.value.keys if isinstance(k, ast.Constant)}
    ctx |= set(re.findall(r"_MODULE_CTX(?:\.setdefault\(|\[)'(\w+)'", text))
    with open(os.path.join(HERE, f'{KEY}.py'), encoding='utf-8') as fh:
        module = parse(fh.read(), f'{KEY}.py')
    for n in ast.walk(module):
        if isinstance(n, ast.Subscript) and isinstance(n.value, ast.Name) and n.value.id == 'ctx' \
                and isinstance(n.slice, ast.Constant) and n.slice.value not in ctx:
            missing(f'{n.slice.value} for modules')
        if isinstance(n, ast.ImportFrom) and n.level == 1 and not n.module:
            for a in n.names:
                if a.name not in registry:
                    missing(f'modules.{a.name}')


# --- before each start of the console --------------------------------------------------------------------

HERE = os.path.dirname(os.path.abspath(__file__))
FILES = {f'{KEY}.py': 'modules', f'{KEY}.html': 'templates', LOGO: 'static/logos'}
TRIES, MINUTES = 3, 10       # so many starts that failed, in so many minutes, and the module is taken out


def write(path, data, like=None):
    """Replaces a file in one step, keeping the owner and mode of the one that is there."""
    st = os.stat(like or path)
    tmp = f'{path}.{KEY}-tmp'
    with open(tmp, 'wb') as fh:
        fh.write(data)
    os.chmod(tmp, st.st_mode & 0o777 if like is None else 0o644)
    if os.geteuid() == 0:
        os.chown(tmp, st.st_uid, st.st_gid)
    os.replace(tmp, path)


def restarts():
    """How many times systemd has started the console again by itself, or None if it won't say."""
    try:
        r = subprocess.run(['systemctl', 'show', '-p', 'NRestarts', '--value', 'takwerx-console'],
                           capture_output=True, text=True, timeout=10)
        return int(r.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def start(app):
    """An infra-TAK update puts its own app.py back, which takes our lines out. This runs before the console starts,
    and puts them in again if they still fit. If they don't, or if the console keeps failing to start on a new
    version, infra-TAK is left as it came, without this module."""
    folder = os.path.dirname(os.path.abspath(app))
    state_file = os.path.join(folder, '.config', f'{KEY}-module.json')
    with open(app, encoding='utf-8', newline='') as fh:
        text = fh.read()
    clean = remove(text)
    this = hashlib.sha256((clean + VERSION).encode()).hexdigest()
    try:
        with open(state_file, encoding='utf-8') as fh:
            state = json.load(fh)
    except (OSError, ValueError):
        state = {}
    now = time.time()
    if state.get('app') != this:
        state = {'app': this, 'starts': [], 'good': False, 'out': ''}
    starts = state['starts']
    if starts and now - starts[-1] > MINUTES * 60:
        state['good'] = True             # it ran for a while, so later trouble isn't the module's
    state['starts'] = [t for t in starts if 0 <= now - t < MINUTES * 60] + [now]

    why = state['out']
    if built_in(text):
        why = 'infra-TAK has this module itself now'
    elif not why and not state['good'] and len(state['starts']) > TRIES:
        # Someone may have restarted it by hand that often, which systemd counts apart.
        by_itself = restarts()
        if len(state['starts']) > 2 * TRIES if by_itself is None else by_itself >= TRIES:
            why = state['out'] = 'the console kept failing to start with it'
    if not why:
        try:
            new = apply(text)
            if new != text or not state.get('checked'):
                check(new, folder)
                state['checked'] = True
        except DoesNotFit as e:
            why = str(e)
    if why:
        if clean != text:
            write(app, clean.encode())
        # A module file that infra-TAK can't use could stop its console, so it goes too. Ours is kept in HERE.
        path = os.path.join(folder, 'modules', f'{KEY}.py')
        if not built_in(text) and os.path.isfile(path):
            with open(path, encoding='utf-8') as fh:
                if REPO_LINE in fh.read():
                    os.remove(path)
        print(f'{NAME}: left out of infra-TAK: {why}. Its own container keeps running.', flush=True)
    else:
        for name, where in FILES.items():
            with open(os.path.join(HERE, name), 'rb') as fh:
                data = fh.read()
            path = os.path.join(folder, where, name)
            try:
                with open(path, 'rb') as fh:
                    same = fh.read() == data
            except OSError:
                same = False
            if not same:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                write(path, data, like=app)
        if new != text:
            write(app, new.encode())
            print(f"{NAME}: put its lines back in infra-TAK's app.py", flush=True)
    tmp = f'{state_file}.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(state, fh)
    os.chmod(tmp, 0o600)
    os.replace(tmp, state_file)


def main():
    if len(sys.argv) not in (3, 4) or sys.argv[1] not in ('apply', 'remove', 'state', 'start'):
        raise SystemExit(__doc__)
    if sys.argv[1] == 'start':
        return start(sys.argv[2])
    with open(sys.argv[2], encoding='utf-8', newline='') as fh:
        text = fh.read()
    if sys.argv[1] == 'state':
        print('built-in' if built_in(text) else 'out' if BEGIN not in text else 'in' if current(text) else 'old')
        return
    if sys.argv[1] == 'apply':
        text = apply(text)
        check(text, os.path.dirname(os.path.abspath(sys.argv[2])))
    else:
        text = remove(text)
    with open(sys.argv[3] if len(sys.argv) == 4 else sys.argv[2], 'w', encoding='utf-8', newline='') as fh:
        fh.write(text)


if __name__ == '__main__':
    main()
