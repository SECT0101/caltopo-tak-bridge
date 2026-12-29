# infra-TAK module

These files let [infra-TAK](https://github.com/takwerx/infra-TAK)'s console deploy the CalTopo TAK Bridge from its Marketplace with one click, the way it deploys Node-RED or TAK Video Restreamer. They follow infra-TAK's guide for module authors (`docs/MODULE-DEVELOPMENT.md` in that project).

**Status:** the module isn't part of infra-TAK yet. Until it is, the infra-TAK installer in each release (`CalTopo-TAK-Bridge-<version>-infra-TAK.zip`) adds it to infra-TAK's console, as the [main README](../../README.md#3-infra-tak) describes. It was checked against the code of infra-TAK 10.5.1-alpha and 10.5.2-alpha, and has been deployed, updated and used on infra-TAK 10.5.1-alpha servers.

**infra-TAK updates:** an update puts infra-TAK's own `app.py` back, which takes the module's lines out. So the installer also puts `infratak_hooks.py` and a copy of the module in `/usr/local/lib/caltopo-infratak`, and a systemd drop-in runs it before each start of the console. It puts the lines back if they still fit: each place they go has to be there once, and every helper they use has to be there and be called the same way. If they don't fit, or the console fails to start three times with them on a new infra-TAK version, it leaves infra-TAK as it came, without the module. The bridge's containers keep running. If infra-TAK gets this module itself one day, it does nothing.

## What the module does

- **Deploy:** checks that Docker is there, fetches this repository at a pinned release (tag and commit, and refuses any other commit), writes a private `.env`, builds and starts the two containers, and waits for both to report healthy. It then publishes the setup page at `caltopo.<fqdn>` behind Authentik.
- **Signing in:** Authentik is the setup page's sign-in, as for the console itself. After Authentik lets someone through, Caddy hands the page their Authentik user name and a secret only Caddy and the console know. The page believes the name only with that secret, and only from Caddy, so a name sent by anything else on the server proves nothing. The page also has a random password of its own, shown on the module's page in the console. It is needed only to open the page on the server itself, without going through Caddy and Authentik.
- **Status, Start, Stop, Restart and the containers' logs** on its page in the console, under the bridge's logo, which also shows on its Marketplace card and in the sidebar.
- **Update:** an **Update** button and a **Check** button sit beside Start, Restart and Stop, as on infra-TAK's Remote Assist page. They ask GitHub for the bridge's newest published release (not a pre-release), the way infra-TAK checks Remote Assist's: the release's name must be a plain version such as `v1.1.0`, and its code must say the same version. The answer is remembered for 30 minutes; Check asks again right away. When the release is newer than what runs, Update gets a blue outline and a dot, and the page says so. Update installs that release and never an older one. Its log shows on the page as it runs and stays there afterward. A failed update is also kept in infra-TAK's record of module updates, so the page still says why after the console restarts. There is one update channel for now (release); a beta channel can be added beside it later.
- **Manual Update:** a box of its own, as TAK Server's upgrade upload is, takes an update file (the `.tar.gz`, such as a release's Source code (tar.gz) file on GitHub), and it is installed the same way, with the same log. The file is checked first: it must be the bridge's code in one folder, with no links and no names that point outside it. If its build fails, the code that was there is put back. The page then names the file it runs, and Update offers GitHub's newest release.
- **Remove:** stops and removes the containers. The bridge's settings volume (maps, certificates, the saved CalTopo credential) is kept unless `purge_data` is set.
- **Ports:** none opened. The setup page listens on `127.0.0.1:8766` only, and Caddy reaches it there. The bridge only connects out, to CalTopo and to TAK Server's port 8089. The setup page's Icons screen also reaches TAK Server's web port (usually 8443) when you push the icon set to TAK Server or send it to a TAK user.

## What the bridge gives the module

Each is in this repository now:

| infra-TAK asks for | Where |
| --- | --- |
| A Docker Compose stack in its own repository, with tagged releases | `docker-compose.yml`, released as `v1.0.3` |
| `GET /health` answering 200, and a version | the setup page's `/health`, which gives `{"status": "ok", "version": "1.0.3"}` |
| Ports that Caddy fronts bound to 127.0.0.1 | `"127.0.0.1:8766:8766"` |
| Data in named volumes | `caltopo-tak-bridge_caltopo-data` |
| Images for amd64 and arm64 | built on the server from `python:3.12-slim-trixie`, with Debian's newest security fixes; every pinned package has amd64 and arm64 wheels, checked against their hashes |
| A license that works with AGPL | GNU GPL version 3 |
| Secrets kept out of logs and settings | the bridge gets the page password and Caddy's sign-in secret only as hashes, in `.env` (mode 600). The console keeps both in its own settings (`caltopo_page_password`, `caltopo_proxy_secret`), so anyone who can read the console's settings can read them too. Caddy reads the secret from its own file on a box whose Caddy secrets are kept private, and from the Caddyfile otherwise, as it does the console's |
| Health monitoring | Docker health checks on both containers |

## What has to be added to infra-TAK's `app.py`

The guide lists these places. Each copies what the Node-RED or TAK Video Restreamer module does there. [`installer/infratak_hooks.py`](../../installer/infratak_hooks.py) adds them all except the name in `admin_only_slugs`, which only changes a line in infra-TAK's log. (`installer/infratak-caltopo.patch` is how 1.0.0 and 1.0.1 did it. The installer needs it to take those lines out.)

1. **`detect_modules()`:** a tile for `caltopo`, with the module's `icon_data` (its icon, shown beside the name, as for the Wazuh modules).
2. **Page route** `/caltopo`, with `@login_required` and `Cache-Control: no-store`. It renders `caltopo.html` with `caltopo` (the detect result), `caltopo_vinfo` (`get_version_info`), `caltopo_url` (`https://` plus the service domain), `caltopo_page_pass` (settings key `caltopo_page_password`) and `fqdn`.
3. **`render_sidebar()`:** a link with the module's icon when `caltopo` is installed.
4. **`SERVICE_DOMAIN_DEFAULTS`:** `'caltopo': 'caltopo'`.
5. **`generate_caddyfile()`**, when installed:
   ```
   caltopo.<fqdn> {
       route {
           request_header -X-Authentik-*
           request_header -X-Caltopo-Proxy-Auth
           <the forward_auth lines, copying X-Authentik-Username, locked to the caltopo-bridge application>
           request_header X-Caltopo-Proxy-Auth <caltopo_proxy_secret, or its {file.} placeholder on a private box>
           reverse_proxy https://127.0.0.1:8766 {
               header_up Host {hostport}
               transport http {
                   tls_insecure_skip_verify
               }
           }
       }
   }
   ```
   The first two lines throw away any copy of the sign-in headers a visitor sent. The secret is added only after Authentik let the visitor through. `'caltopo': 'infratak-proxy-auth-caltopo'` goes in `_CADDY_PROXY_AUTH_FILES`, and a `_caltopo_proxy_token(settings)` beside `_atlas_device_proxy_token` gives the header's value: the secret itself, or on a private box the `{file.}` placeholder after writing Caddy's file, or nothing (no header line) if that fails. `header_up Host {hostport}` passes the page's web address on to it. Without it, Caddy 2.11 and newer send `127.0.0.1:8766` in its place, and the page refuses its own sign-in form. `tls_insecure_skip_verify` turns off Caddy's check of the page's certificate, which the page made for itself. That is safe only because Caddy and the page are on the same server.
6. **`/api/modules/version`:** `_set('caltopo', ...)` when installed.
7. **`run_full_uninstall()`:** `mod_registry.uninstall_module('caltopo', ...)` in a try/except.
8. **`_ensure_app_access_policies()`:** `caltopo-bridge` in `admin_only_slugs`, and a new `_ensure_authentik_caltopo_app(fqdn, ak_token, plog=None, settings=None)` made like `_ensure_authentik_tvr_app` (slug `caltopo-bridge`, external host `https://caltopo.<fqdn>`, forward authentication). The module calls it after deploying, with the Authentik access key read the way the TAK Video Restreamer module reads it.
9. **Optional, fail2ban:** the setup page writes `wrong page password from <address>` to `logs/setup-page.log` in its volume (`/var/lib/docker/volumes/caltopo-tak-bridge_caltopo-data/_data/logs/setup-page.log`). A jail with `failregex = wrong page password from <HOST>$` bans repeat offenders at the firewall, as infra-TAK does for MeshRelay.

## Checked against infra-TAK's own code

The module was checked against infra-TAK 10.5.1-alpha (commit `cfdd99d`): how `register_module` and `job_log` are imported and what `register_module` takes, the deploy and uninstall signatures, `control_map`, `extra_routes` getting `login_required` from the registry, and the console helpers it calls (`_broker_compose`, `probe_run`, `_docker_probe`, `_install_docker_engine`, `_caddy_reload`, `_deregister_authentik_proxy_app` and `generate_caddyfile`). `probe_run` returns bytes unless it is given `text=True`, so the module passes `capture_output=True, text=True`, as infra-TAK's own modules do.

## Sending it to infra-TAK

Done: this repository is public, so infra-TAK servers can fetch it, and the release is tagged `v1.0.3`, with its commit in `SHA` in `modules/caltopo.py`.

Each of the rest needs the repository owner's go-ahead:

1. Open an issue on infra-TAK describing the module: no public ports, subdomain `caltopo`, Authentik forward authentication, and the pinned tag and commit.
2. Fork infra-TAK, branch from `dev`, add `modules/caltopo.py`, `templates/caltopo.html`, `static/logos/caltopo-bridge-logo.png` and the `app.py` changes, with SPDX headers on the new code files, and sign each commit (`git commit -s`).
3. Test deploy, control, update and remove on Ubuntu 22.04 and Rocky Linux 9 servers, then open one pull request against `dev`.
