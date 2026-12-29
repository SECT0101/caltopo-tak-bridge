#!/bin/bash
# CalTopo TAK Bridge @VERSION@: adds the CalTopo Bridge to infra-TAK's Marketplace.
#
#   sudo bash install-caltopo-bridge-infratak-@VERSION@.sh              checks first, shows what it will do, asks once
#   sudo bash install-caltopo-bridge-infratak-@VERSION@.sh --uninstall  takes it out of infra-TAK's console again
#
# Tried on infra-TAK @TRIED@. On any other version it first checks that the module still
# fits, and stops with nothing changed if it doesn't.
# After it, press Deploy on the CalTopo Bridge page in infra-TAK's Marketplace.
set -euo pipefail
umask 022

VERSION='@VERSION@'
TAG='@TAG@'
SHA='@SHA@'
LIB='/usr/local/lib/caltopo-infratak'
DROPIN='/etc/systemd/system/takwerx-console.service.d/50-caltopo-module.conf'
REPO_URL='https://github.com/SECT0101/caltopo-tak-bridge.git'
AK='http://127.0.0.1:9090'
SLUG='caltopo-bridge'          # the Authentik application infra-TAK makes for the module at Deploy
BRIDGE='caltopo-tak-bridge-bridge-1'
BACKUPS='/root/caltopo-bridge-infratak-backup'
MODE="${1:-install}"

say()  { printf '%s\n' "$*"; }
ok()   { printf '  \xe2\x9c\x93 %s\n' "$*"; }
die()  { printf '\nSTOPPED: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "run it with sudo: sudo bash $0"
for t in docker git patch curl python3 sha256sum systemctl base64 tar; do
  command -v "$t" >/dev/null || die "$t is not installed on this server."
done

# --- where infra-TAK lives -------------------------------------------------------------------------------
DIR=$(systemctl show -p WorkingDirectory --value takwerx-console 2>/dev/null || true)
CUSER=$(systemctl show -p User --value takwerx-console 2>/dev/null || true)
[ -n "$DIR" ] && [ -f "$DIR/app.py" ] || die "infra-TAK's console (takwerx-console) wasn't found on this server."
[ -n "$CUSER" ] || CUSER=root
CHOME=$(systemctl show -p Environment --value takwerx-console 2>/dev/null | tr ' ' '\n' | sed -n 's/^HOME=//p' | head -1)
[ -n "$CHOME" ] || CHOME=$(getent passwd "$CUSER" | cut -d: -f6)
PORT=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("console_port", 5001))' "$DIR/.config/settings.json" 2>/dev/null || echo 5001)
INSTALL_DIR="$CHOME/caltopo-tak-bridge"          # where the module keeps its copy of the bridge (modules/caltopo.py)
APP="$DIR/app.py"
OWNER=$(stat -c '%U:%G' "$APP")

WORK=$(mktemp -d /tmp/caltopo-bridge-infratak.XXXXXX)
HDR="$WORK/auth-header"
trap 'rm -rf "$WORK"' EXIT
sed -n '/^__PAYLOAD_BELOW__$/,$p' "$0" | tail -n +2 | base64 -d | tar -xz -C "$WORK" \
  || die "this file is incomplete. Download it again."

# in, out, old or built-in (see infratak_hooks.py), or patched: the lines as releases 1.0.0 and 1.0.1 put them in
app_state() {
  local st; st=$(python3 "$WORK/infratak_hooks.py" state "$APP")
  if [ "$st" = built-in ] && patch --dry-run --no-backup-if-mismatch -s -R -p1 -d "$DIR" < "$WORK/infratak-caltopo.patch" >/dev/null 2>&1; then
    st=patched
  fi
  echo "$st"
}
# without_lines <file>: a copy of app.py with none of the CalTopo Bridge lines in it
without_lines() {
  mkdir -p "$WORK/try"; cp "$APP" "$WORK/try/app.py"
  if [ "$(app_state)" = patched ]; then
    patch --no-backup-if-mismatch -s -R -p1 -d "$WORK/try" < "$WORK/infratak-caltopo.patch" >/dev/null 2>&1 || return 1
  fi
  python3 "$WORK/infratak_hooks.py" remove "$WORK/try/app.py" "$1" || return 1
  python3 -c 'import ast,sys; ast.parse(open(sys.argv[1], encoding="utf-8").read())' "$1"
}
# keep_in: puts the module's files and infratak_hooks.py in $LIB, and has them checked before each start of the
# console, so the module comes back by itself after an infra-TAK update.
keep_in() {
  install -d -m 755 "$LIB" "$(dirname "$DROPIN")"
  local f
  for f in infratak_hooks.py caltopo.py caltopo.html caltopo-bridge-logo.png; do install -m 644 "$WORK/$f" "$LIB/$f"; done
  printf '%s\n' "# CalTopo Bridge: puts its lines back in infra-TAK after an infra-TAK update" '[Service]' \
    "ExecStartPre=-/usr/bin/python3 -I $LIB/infratak_hooks.py start app.py" > "$DROPIN"
  rm -f "$DIR/.config/caltopo-module.json"          # what it noted about earlier starts
  systemctl daemon-reload
}
keep_out() {
  rm -f "$DROPIN" "$DIR/.config/caltopo-module.json"; rm -rf "$LIB"; systemctl daemon-reload || true
  rmdir "$(dirname "$DROPIN")" 2>/dev/null || true
}

restart_console() {
  # Returns 0 once the console answers on its port again (up to 5 minutes), 1 if it doesn't.
  local since log code=000
  since=$(date '+%Y-%m-%d %H:%M:%S')
  say "  Restarting the infra-TAK console (it can take a few minutes to answer again)..."
  systemctl restart takwerx-console
  for _ in $(seq 100); do
    sleep 3
    code=$(curl -sk -o /dev/null -m 5 -w '%{http_code}' "https://127.0.0.1:$PORT/login" 2>/dev/null || true)
    case "$code" in 000) code=$(curl -s -o /dev/null -m 5 -w '%{http_code}' "http://127.0.0.1:$PORT/login" 2>/dev/null || true) ;; esac
    case "$code" in 000|502|503) ;; *) break ;; esac
  done
  log=$(journalctl -u takwerx-console --since "$since" --no-pager 2>/dev/null | grep -i caltopo || true)
  if grep -iE 'error|traceback|failed' >/dev/null <<<"$log"; then
    say "  The console's log mentions a CalTopo problem:"
    printf '%s\n' "$log" | tail -5 | sed 's/^/    /'
  fi
  case "$code" in 000|502|503) return 1 ;; esac
  ok "The console restarted and is answering"
}

# --- uninstall -------------------------------------------------------------------------------------------
if [ "$MODE" = --uninstall ]; then
  wd=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' "$BRIDGE" 2>/dev/null || true)
  [ "$wd" = "$INSTALL_DIR" ] && die "the CalTopo Bridge is still deployed. In infra-TAK, open CalTopo Bridge and press Remove first, then run this again."
  case "$(app_state)" in
    in|old|patched)
      without_lines "$WORK/clean.py" \
        || die "the CalTopo Bridge lines couldn't be taken out of $APP. Nothing was changed."
      mkdir -p "$BACKUPS"; chmod 700 "$BACKUPS"; cp -p "$APP" "$BACKUPS/app.py.before-uninstall"
      keep_out
      cat "$WORK/clean.py" > "$APP"
      ok "Took the CalTopo Bridge lines out of $APP" ;;
    *) keep_out; ok "$APP has no CalTopo Bridge lines" ;;
  esac
  for f in modules/caltopo.py templates/caltopo.html static/logos/caltopo-bridge-logo.png; do
    [ -f "$DIR/$f" ] && rm -f "$DIR/$f" && ok "Removed $DIR/$f"
  done
  rm -f "$DIR/modules/__pycache__"/caltopo.*.pyc
  restart_console || die "the console isn't answering yet. See: journalctl -u takwerx-console -n 50"
  say ""
  say "The CalTopo Bridge is out of infra-TAK's console. Left in place:"
  [ -e "$INSTALL_DIR" ] && say "  $INSTALL_DIR (the bridge's code)"
  docker volume inspect caltopo-tak-bridge_caltopo-data >/dev/null 2>&1 \
    && say "  the bridge's settings (Docker volume caltopo-tak-bridge_caltopo-data)"
  say "  the copies in $BACKUPS"
  exit 0
fi
[ "$MODE" = install ] || die "unknown option '$MODE'. Use no option, or --uninstall"

# --- checks (nothing is changed here) --------------------------------------------------------------------
say "CalTopo TAK Bridge $VERSION for infra-TAK. Checking this server..."
ITK=$(sed -nE 's/^VERSION = "([^"]+)".*/\1/p' "$APP" | head -1); ITK=${ITK:-(unknown version)}
STATE=$(app_state)
[ "$STATE" != built-in ] || die "infra-TAK $ITK has the CalTopo Bridge in its Marketplace itself, so this file isn't needed. Nothing was changed."
# The app.py this run will leave, made on a copy now, so nothing is changed if it doesn't come out right.
NEW_APP="$WORK/new-app.py"
if [ "$STATE" = patched ]; then
  without_lines "$WORK/clean.py" \
    || die "$APP has CalTopo Bridge lines from an earlier build, which this file can't update. Nothing was changed."
  mkdir -p "$WORK/tree"; ln -s "$DIR/modules" "$WORK/tree/modules"; cp "$WORK/clean.py" "$WORK/tree/app.py"
  python3 "$WORK/infratak_hooks.py" apply "$WORK/tree/app.py" "$NEW_APP" \
    || die "the CalTopo Bridge lines don't fit infra-TAK $ITK (the line above says why). Nothing was changed."
else
  python3 "$WORK/infratak_hooks.py" apply "$APP" "$NEW_APP" \
    || die "the CalTopo Bridge lines don't fit infra-TAK $ITK (the line above says why). Look for a newer CalTopo TAK Bridge release. Nothing was changed."
fi
case "$STATE" in
  out) ok "infra-TAK $ITK in $DIR, running as $CUSER" ;;
  *)   ok "infra-TAK $ITK in $DIR already has the CalTopo Bridge lines" ;;
esac

# The setup page's web address, worked out as infra-TAK does (caltopo_domain, else caltopo.<domain>). Caddy can
# only get its certificate once that name points to this server, so say so now (a warning, nothing stops).
read -r CT_HOST FQDN_HOST < <(python3 - "$DIR/.config/settings.json" <<'PYEOF'
import json, sys
try:
    s = json.load(open(sys.argv[1]))
except Exception:
    s = {}
fqdn = (s.get('fqdn') or '').strip()
custom = (s.get('caltopo_domain') or '').strip()
if custom:
    host = custom if '.' in custom else (f'{custom}.{fqdn}' if fqdn else custom)
else:
    host = f'caltopo.{fqdn}' if fqdn else ''
print(host.split(':')[0] or '-', fqdn.split(':')[0] or '-')
PYEOF
) || true
[ -n "${CT_HOST:-}" ] && [ "$CT_HOST" != - ] \
  || die "infra-TAK has no domain set yet (Caddy's setup in the console). Nothing was changed."
CT_IPS=$(getent ahosts "$CT_HOST" 2>/dev/null | awk '{print $1}' | sort -u | tr '\n' ' ' || true)
MY_IPS=" $(hostname -I 2>/dev/null || true) $(getent ahosts "$FQDN_HOST" 2>/dev/null | awk '{print $1}' | sort -u | tr '\n' ' ' || true) "
DNS_OK=no
for ip in $CT_IPS; do case "$MY_IPS" in *" $ip "*) DNS_OK=yes ;; esac; done
if [ "$DNS_OK" = yes ]; then
  ok "$CT_HOST points to this server"
elif [ -z "$CT_IPS" ]; then
  say "  ! $CT_HOST has no DNS record yet. Add one pointing to this server before you press Deploy,"
  say "    or the setup page can't get its certificate. Everything else here works without it."
else
  say "  ! $CT_HOST points to ${CT_IPS% }, which isn't this server. Fix that DNS record before you press Deploy."
fi

# A Caddy entry for the same address, made by hand (for the Docker version), would make Caddy refuse infra-TAK's.
HAND_CADDY=$(grep -lE "^[[:space:]]*(https?://)?${CT_HOST//./\\.}(:[0-9]+)?[[:space:]]*(,|\{|$)" /etc/caddy/snippets.d/*.caddy 2>/dev/null || true)
[ -z "$HAND_CADDY" ] || die "$(printf '%s ' $HAND_CADDY)already publishes $CT_HOST in Caddy. infra-TAK publishes it for the CalTopo Bridge itself, and Caddy refuses two. Take that entry out, run: systemctl reload caddy, then run this file again. Nothing was changed."

# An earlier copy of the module (from an earlier release of this file) is replaced; anything else stops here.
OLD_MOD=''
if [ -e "$DIR/modules/caltopo.py" ] && ! cmp -s "$DIR/modules/caltopo.py" "$WORK/caltopo.py"; then
  if grep -q "^REPO = '$REPO_URL'" "$DIR/modules/caltopo.py" \
     && grep -qE "^TAG = '(test-[0-9a-f]{7}|v[0-9]+\.[0-9]+\.[0-9]+)'" "$DIR/modules/caltopo.py"; then
    OLD_MOD=$(sed -nE "s/^TAG = '([^']+)'.*/\1/p" "$DIR/modules/caltopo.py")
    ok "Found an earlier copy of the CalTopo Bridge module ($OLD_MOD)"
  else
    die "$DIR/modules/caltopo.py already exists and isn't the CalTopo Bridge module. Nothing was changed."
  fi
fi
if [ -e "$DIR/templates/caltopo.html" ] && ! cmp -s "$DIR/templates/caltopo.html" "$WORK/caltopo.html" && [ -z "$OLD_MOD" ]; then
  die "$DIR/templates/caltopo.html already exists and isn't the CalTopo Bridge module's page. Nothing was changed."
fi

# The Docker version of the bridge, if it already runs here. Its containers have the same names as the module's,
# and its settings volume is the same one, so the module carries on with its maps and certificates.
DOCKER_WD=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' "$BRIDGE" 2>/dev/null || true)
ENABLED=$(python3 -c 'import json,sys; print(bool(json.load(open(sys.argv[1])).get("caltopo_enabled")))' "$DIR/.config/settings.json" 2>/dev/null || echo False)
STOP_HERE=no           # containers running from the module's folder that infra-TAK doesn't count as deployed
DOWN_ELSEWHERE=no      # the Docker version, running from another folder
DEPLOYED=no
if [ -n "$DOCKER_WD" ]; then
  if [ "$DOCKER_WD" = "$INSTALL_DIR" ]; then
    if [ "$ENABLED" = True ]; then DEPLOYED=yes; ok "The CalTopo Bridge is deployed and running"
    else STOP_HERE=yes; ok "Found the CalTopo Bridge running from $INSTALL_DIR, but not deployed by infra-TAK"; fi
  else
    DOWN_ELSEWHERE=yes
    ok "Found the Docker version of the CalTopo Bridge running from $DOCKER_WD"
  fi
fi
# The module keeps a git copy of the bridge in $INSTALL_DIR. A folder there that isn't one (the Docker version
# from a zip) is moved aside, with nothing in it deleted.
ASIDE=''
if [ -e "$INSTALL_DIR" ] && [ ! -e "$INSTALL_DIR/.git" ]; then
  [ -f "$INSTALL_DIR/docker-compose.yml" ] && grep -q '^name: caltopo-tak-bridge' "$INSTALL_DIR/docker-compose.yml" \
    || die "$INSTALL_DIR already exists and isn't the CalTopo TAK Bridge. Move it somewhere else, then run this file again. Nothing was changed."
  ASIDE="$INSTALL_DIR.docker-version"
  [ -e "$ASIDE" ] && ASIDE="$INSTALL_DIR.docker-version-$(date +%Y%m%d-%H%M%S)"
  ok "Found the Docker version's folder $INSTALL_DIR, which is where the module keeps its own copy of the code"
elif [ -e "$INSTALL_DIR/.git" ]; then
  origin=$(git -c safe.directory='*' -C "$INSTALL_DIR" remote get-url origin 2>/dev/null || true)
  o=${origin,,}; o=${o%/}; o=${o%.git}; r=${REPO_URL,,}; r=${r%.git}
  [ "$o" = "$r" ] \
    || die "$INSTALL_DIR is a git copy of something else (${origin:-no origin}). Move it somewhere else, then run this file again. Nothing was changed."
  ok "Found a copy of the bridge's code in $INSTALL_DIR, which the module will use"
fi

# The Authentik application for the setup page. infra-TAK's Deploy makes one called $SLUG; one made by hand for
# the same address would get in its way. Authentik's access key is read the way infra-TAK reads it (AUTHENTIK_TOKEN,
# then AUTHENTIK_BOOTSTRAP_TOKEN, in ~/authentik/.env then /root/authentik/.env). It goes straight into a file
# only root can read, and is never shown.
python3 - "$WORK" "$CHOME/authentik/.env" /root/authentik/.env <<'PYEOF'
import os, sys
work, files = sys.argv[1], sys.argv[2:]
n = 0
for path in files:
    try:
        lines = open(path, encoding='utf-8', errors='replace').read().splitlines()
    except OSError:
        continue
    for key in ('AUTHENTIK_TOKEN', 'AUTHENTIK_BOOTSTRAP_TOKEN'):
        for line in lines:
            line = line.strip()
            if line.startswith(key + '='):
                val = line.split('=', 1)[1].strip()
                if len(val) > 1 and val[0] == val[-1] and val[0] in '"\'':
                    val = val[1:-1]
                if val:
                    n += 1
                    fd = os.open(os.path.join(work, f'auth-header-{n}'), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    os.write(fd, f'Authorization: Bearer {val}\n'.encode())
                    os.close(fd)
                break
PYEOF
code=none
for h in "$WORK"/auth-header-*; do
  [ -f "$h" ] || continue
  code=$(curl -sS -m 15 -o "$WORK/providers.json" -w '%{http_code}' -H @"$h" "$AK/api/v3/providers/proxy/?page_size=100" 2>/dev/null || true)
  case "$code" in 200) mv "$h" "$HDR"; break ;; esac
done
rm -f "$WORK"/auth-header-*
case "$code" in
  none) die "Authentik's access key wasn't found in $CHOME/authentik/.env or /root/authentik/.env. The CalTopo Bridge signs in through Authentik, so deploy Authentik in infra-TAK first. Nothing was changed." ;;
  200) ok "Authentik answers, and its access key works" ;;
  *) die "Authentik didn't accept its access key or didn't answer ($code) at $AK. Nothing was changed." ;;
esac
# Applications made by hand for the setup page's address: "slug provider-pk" lines.
HAND_APPS=$(python3 - "$WORK/providers.json" "https://$CT_HOST" "$SLUG" <<'PYEOF'
import json, sys
data, host, slug = json.load(open(sys.argv[1])), sys.argv[2].rstrip('/').lower(), sys.argv[3]
for p in data.get('results') or []:
    if str(p.get('external_host') or '').rstrip('/').lower() == host:
        app = str(p.get('assigned_application_slug') or '')
        if app != slug:
            print(app or '-', p.get('pk'))
PYEOF
)
if [ -n "$HAND_APPS" ]; then
  while read -r a pk; do
    if [ "$a" = - ]; then ok "Found an Authentik provider for https://$CT_HOST with no application (number $pk)"
    else ok "Found the Authentik application $a for https://$CT_HOST, made by hand"; fi
  done <<<"$HAND_APPS"
fi

# --- the plan --------------------------------------------------------------------------------------------
BACKUP="$BACKUPS/$(date +%Y%m%d-%H%M%S)"
say ""
say "This is what it will do:"
n=1
say "  $n. Keep a copy of everything it changes in $BACKUP"; n=$((n+1))
if [ -n "$HAND_APPS" ]; then
  say "  $n. Delete what was made by hand in Authentik for https://$CT_HOST, because Deploy makes its own:"
  while read -r a pk; do
    if [ "$a" = - ]; then say "     the provider number $pk"; else say "     the application $a and its provider"; fi
  done <<<"$HAND_APPS"
  n=$((n+1))
fi
if [ "$DOWN_ELSEWHERE" = yes ]; then
  say "  $n. Stop the Docker version of the bridge in $DOCKER_WD (docker compose down). Its settings (maps,"
  say "     certificates, the saved CalTopo credential) are kept, and infra-TAK's version carries on with them."
  say "     The folder stays where it is."; n=$((n+1))
fi
if [ "$STOP_HERE" = yes ]; then
  say "  $n. Stop the bridge running from $INSTALL_DIR, so infra-TAK shows its Deploy button."
  say "     Its settings are kept, and Deploy carries on with them."; n=$((n+1))
fi
if [ -n "$ASIDE" ]; then
  say "  $n. Move the Docker version's folder $INSTALL_DIR to $ASIDE (nothing in it is deleted)."; n=$((n+1))
fi
if [ -n "$OLD_MOD" ]; then
  say "  $n. Replace the module's files in $DIR (modules/caltopo.py, templates/caltopo.html and"
  say "     static/logos/caltopo-bridge-logo.png) with the ones for $TAG"; n=$((n+1))
elif [ ! -e "$DIR/modules/caltopo.py" ]; then
  say "  $n. Add the CalTopo Bridge module's 3 files to $DIR (the module, its page and its logo)"; n=$((n+1))
fi
if [ "$STATE" != in ]; then
  say "  $n. Add its lines to $APP, so infra-TAK shows the CalTopo Bridge in its Marketplace and"
  say "     sidebar, publishes its setup page and signs people in to it"; n=$((n+1))
fi
say "  $n. Put a small script in $LIB that runs before each start of the"
say "     console. An infra-TAK update takes the module's lines out, and the script puts them back if they still"
say "     fit. If they don't, infra-TAK runs without the module until there is a newer CalTopo TAK Bridge release."; n=$((n+1))
say "  $n. Restart the infra-TAK console (about a minute). TAK Server and everything else keep running."
say ""
read -r -p "Type yes to go ahead, anything else to stop: " answer
[ "$answer" = yes ] || die "you didn't type yes. Nothing was changed."
say ""

# --- do it -----------------------------------------------------------------------------------------------
mkdir -p "$BACKUP"; chmod 700 "$BACKUPS" "$BACKUP"
cp -p "$APP" "$BACKUP/app.py"
for f in modules/caltopo.py templates/caltopo.html static/logos/caltopo-bridge-logo.png; do
  [ -f "$DIR/$f" ] && cp -p "$DIR/$f" "$BACKUP/$(basename "$f")"
done
cp -p /etc/caddy/Caddyfile "$BACKUP/" 2>/dev/null || true
cp -p "$WORK/providers.json" "$BACKUP/authentik-providers.json" 2>/dev/null || true
ok "Copies kept in $BACKUP"

if [ -n "$HAND_APPS" ]; then
  while read -r a pk; do
    if [ "$a" != - ]; then
      curl -sS -o "$BACKUP/authentik-app-$a.json" -H @"$HDR" "$AK/api/v3/core/applications/$a/" 2>/dev/null || true
      c=$(curl -sS -o /dev/null -w '%{http_code}' -X DELETE -H @"$HDR" "$AK/api/v3/core/applications/$a/" || true)
      case "$c" in 204|404) ;; *) die "Authentik refused to delete the application $a ($c). Run this file again to carry on." ;; esac
    fi
    c=$(curl -sS -o /dev/null -w '%{http_code}' -X DELETE -H @"$HDR" "$AK/api/v3/providers/proxy/$pk/" || true)
    case "$c" in 204|404) ;; *) say "  Authentik didn't delete the provider number $pk ($c). Delete it under Applications > Providers in Authentik." ;; esac
    if [ "$a" = - ]; then ok "Deleted the Authentik provider number $pk"; else ok "Deleted the Authentik application $a"; fi
  done <<<"$HAND_APPS"
fi
rm -f "$HDR"

if [ "$DOWN_ELSEWHERE" = yes ]; then
  (cd "$DOCKER_WD" && docker compose down) >/dev/null 2>&1 || die "the Docker version of the bridge didn't stop."
  ok "Stopped the Docker version of the bridge (its settings are kept)"
fi
if [ "$STOP_HERE" = yes ]; then
  (cd "$INSTALL_DIR" && docker compose stop) >/dev/null 2>&1 || die "the bridge in $INSTALL_DIR didn't stop. Nothing else was changed."
  ok "Stopped the bridge in $INSTALL_DIR (its settings are kept)"
fi
if [ -n "$ASIDE" ]; then
  mv "$INSTALL_DIR" "$ASIDE" || die "$INSTALL_DIR couldn't be moved to $ASIDE."
  ok "Moved the Docker version's folder to $ASIDE"
fi

install -m 644 -o "${OWNER%%:*}" -g "${OWNER##*:}" "$WORK/caltopo.py" "$DIR/modules/caltopo.py"
install -m 644 -o "${OWNER%%:*}" -g "${OWNER##*:}" "$WORK/caltopo.html" "$DIR/templates/caltopo.html"
install -d "$DIR/static/logos"
install -m 644 -o "${OWNER%%:*}" -g "${OWNER##*:}" "$WORK/caltopo-bridge-logo.png" "$DIR/static/logos/caltopo-bridge-logo.png"
ok "Put the module's files in $DIR (modules/caltopo.py, templates/caltopo.html, static/logos/caltopo-bridge-logo.png)"
if [ "$STATE" != in ]; then
  cat "$NEW_APP" > "$APP"          # the same file, owner and mode: only what is in it changes
  ok "Added the CalTopo Bridge lines to app.py"
fi
[ ! -d "$LIB" ] || cp -a "$LIB" "$BACKUP/lib"
keep_in
ok "The module will come back by itself after an infra-TAK update"

if ! restart_console; then
  say "  The console didn't answer within 5 minutes, so infra-TAK's code is being put back as it was."
  keep_out
  cp -p "$BACKUP/app.py" "$APP"
  rm -f "$DIR/modules/caltopo.py" "$DIR/templates/caltopo.html" "$DIR/static/logos/caltopo-bridge-logo.png"
  [ -f "$BACKUP/caltopo.py" ] && cp -p "$BACKUP/caltopo.py" "$DIR/modules/caltopo.py"
  [ -f "$BACKUP/caltopo.html" ] && cp -p "$BACKUP/caltopo.html" "$DIR/templates/caltopo.html"
  [ -f "$BACKUP/caltopo-bridge-logo.png" ] && cp -p "$BACKUP/caltopo-bridge-logo.png" "$DIR/static/logos/caltopo-bridge-logo.png"
  if [ -d "$BACKUP/lib" ]; then cp -a "$BACKUP"/lib/. "$WORK/"; keep_in; fi
  if [ -n "$ASIDE" ] && [ -e "$ASIDE" ] && [ ! -e "$INSTALL_DIR" ]; then
    mv "$ASIDE" "$INSTALL_DIR" && ok "Moved the Docker version's folder back to $INSTALL_DIR"
  fi
  if [ "$DOWN_ELSEWHERE" = yes ]; then
    (cd "$DOCKER_WD" && docker compose up -d) >/dev/null 2>&1 && ok "Started the Docker version of the bridge again"
  fi
  if [ "$STOP_HERE" = yes ]; then
    (cd "$INSTALL_DIR" && docker compose start) >/dev/null 2>&1 && ok "Started the bridge in $INSTALL_DIR again"
  fi
  restart_console || true
  die "the console didn't start with the CalTopo Bridge, so infra-TAK's code is back as it was. See: journalctl -u takwerx-console -n 80"
fi
say ""
if [ "$DEPLOYED" = yes ]; then
  say "Done. Reload the CalTopo Bridge page in infra-TAK. Its Update button installs the newest release."
  exit 0
fi
say "Done. In infra-TAK, open Marketplace, then CalTopo Bridge, and press Deploy."
say "Deploy builds the bridge (a few minutes) and sets up https://$CT_HOST in Caddy and Authentik."
say "Then open https://$CT_HOST and sign in with your Authentik admin account."
say "To take the CalTopo Bridge out of infra-TAK again: press Remove on its page, then: sudo bash $0 --uninstall"
exit 0
__PAYLOAD_BELOW__
