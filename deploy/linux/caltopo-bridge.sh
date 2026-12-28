#!/bin/sh
# CalTopo TAK Bridge on a Linux computer, without Docker (Ubuntu, Debian, Raspberry Pi OS 64-bit, Rocky, Alma,
# RHEL, Fedora). Run it from the unzipped bridge folder, with sudo:
#
#   sudo sh deploy/linux/caltopo-bridge.sh install     Install the bridge and its setup page, or update them, and run
#                                                      them in the background, from now on and every time the
#                                                      computer starts. Asks for the setup page's password.
#   sudo sh deploy/linux/caltopo-bridge.sh status      Whether the bridge is running, each map's state, and the
#                                                      newest lines of its log.
#   sudo sh deploy/linux/caltopo-bridge.sh restart     Restart the bridge.
#   sudo sh deploy/linux/caltopo-bridge.sh uninstall   Stop both and remove them. The settings are kept.
#
# The bridge's code goes in /opt/caltopo-tak-bridge, where only root can change it. Its settings, certificates,
# saved passwords and logs are in /var/lib/caltopo-tak-bridge, which only the bridge's own account (caltopo-bridge)
# can open. The bridge and its page run as that account, which can't log in and has no other rights.
set -eu

APP=/opt/caltopo-tak-bridge
DATA=/var/lib/caltopo-tak-bridge
CONFIG=$DATA/config.yaml
ACCOUNT=caltopo-bridge
UNITS=/etc/systemd/system
BRIDGE_UNIT=caltopo-tak-bridge.service
PAGE_UNIT=caltopo-tak-bridge-setup.service
PORT=8766
PY=$APP/venv/bin/python
FIREWALL_NOTE=$APP/.firewall

PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH
# pip takes no settings from anywhere: not from PIP_* variables, nor from its config files.
for v in $(env | sed -n 's/^\(PIP_[A-Za-z0-9_]*\)=.*/\1/p'); do unset "$v"; done
PIP_CONFIG_FILE=/dev/null
export PIP_CONFIG_FILE

CMD=${1:-}
HERE=$(cd "$(dirname "$0")" && pwd -P)
SELF=$HERE/$(basename "$0")
SRC=$(cd "$HERE/../.." && pwd -P)
cd /

say() { printf '%s\n' "$*"; }
die() { printf '%s\n' "$*" >&2; exit 1; }

need_root() {
    [ "$(id -u)" -eq 0 ] || die "Run it with sudo:  sudo sh $0 $CMD"
}

need_installed() {
    [ -f "$UNITS/$BRIDGE_UNIT" ] || die "The bridge isn't installed on this computer. Install it with:  sudo sh $0 install"
}

ask_yes() {   # $1 = the question. Yes only for an answer starting with y or Y; no when nobody is there to answer.
    printf '%s [y/N] ' "$1"
    answer=""
    read -r answer || true
    case "$answer" in [Yy]*) return 0 ;; *) return 1 ;; esac
}

# A Python that only root can change (so nobody else can change what the bridge runs), version 3.11 or newer.
py_ok() {
    p=$(readlink -f "$1" 2>/dev/null) || return 1
    [ -f "$p" ] && [ -x "$p" ] || return 1
    [ "$(stat -c %u "$p")" = 0 ] || return 1
    case "$(stat -c %A "$p")" in ?????w????|????????w?) return 1 ;; esac
    "$p" -I -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null
}

# The first such Python that can also make a venv (Debian and Ubuntu keep that in a package of its own).
find_python() {
    for n in python3 python3.14 python3.13 python3.12 python3.11; do
        for d in /usr/bin /usr/local/bin; do
            if py_ok "$d/$n" && "$d/$n" -I -c 'import ensurepip, venv' 2>/dev/null; then
                say "$d/$n"
                return 0
            fi
        done
    done
    return 1
}

install_python() {
    os=$( [ -r /etc/os-release ] && . /etc/os-release; printf '%s %s' "${ID:-}" "${ID_LIKE:-}" )
    case "$os" in
        *debian*|*ubuntu*|*raspbian*)
            say "Installing Python with apt..."
            apt-get update
            [ -x /usr/bin/python3 ] || DEBIAN_FRONTEND=noninteractive apt-get install -y python3
            if py_ok /usr/bin/python3; then
                DEBIAN_FRONTEND=noninteractive apt-get install -y python3-venv
            elif apt-cache show python3.11-venv >/dev/null 2>&1; then
                # Ubuntu 22.04 and other systems whose own Python is older than 3.11.
                DEBIAN_FRONTEND=noninteractive apt-get install -y python3.11 python3.11-venv
            fi
            ;;
        *fedora*)
            say "Installing Python with dnf..."
            dnf install -y python3
            ;;
        *rhel*|*centos*|*rocky*|*almalinux*)
            say "Installing Python 3.11 with dnf..."
            dnf install -y python3.11
            ;;
    esac
}

as_bridge() {   # run a command as the bridge's account: what it makes is that account's own, and what it reads in
                # the settings folder is read with that account's rights, not root's
    runuser -u "$ACCOUNT" -- "$@"
}

has_password() {   # the page has a password when its settings hold one
    as_bridge "$PY" -I -c '
import json, sys
try:
    d = json.load(open(sys.argv[1], encoding="utf-8"))
except (OSError, ValueError):
    sys.exit(1)
sys.exit(0 if str(d.get("password_hash", "")).startswith("scrypt$") else 1)' "$DATA/setup-page.json"
}

saved_listen() {   # "127.0.0.1" when the page was kept to this computer with set-password --listen
    as_bridge "$PY" -I -c '
import json, sys
try:
    print(json.load(open(sys.argv[1], encoding="utf-8")).get("listen", ""))
except (OSError, ValueError, AttributeError):
    pass' "$DATA/setup-page.json"
}

fingerprint() {
    cert=$DATA/setup-page-cert.pem
    i=0
    while [ $i -lt 15 ] && [ ! -f "$cert" ]; do sleep 1; i=$((i + 1)); done
    [ -f "$cert" ] || return 0
    fp=$(as_bridge "$PY" -I -c '
import hashlib, ssl, sys
der = ssl.PEM_cert_to_DER_cert(open(sys.argv[1], encoding="ascii").read())
print(":".join("%02X" % b for b in hashlib.sha256(der).digest()))' "$cert" 2>/dev/null) || return 0
    say "Setup page certificate fingerprint (SHA-256): $fp"
    say "  When the browser warns about the page's certificate, its details should show this. If not, don't type the password."
}

open_firewall() {
    if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q '^Status: active'; then
        ufw allow "$PORT/tcp" comment 'CalTopo TAK Bridge setup page' >/dev/null
        say ufw > "$FIREWALL_NOTE"
        say "Opened port $PORT in the firewall (ufw) for the setup page."
    elif command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1; then
        firewall-cmd --quiet --permanent --add-port="$PORT/tcp"
        firewall-cmd --quiet --reload
        say firewalld > "$FIREWALL_NOTE"
        say "Opened port $PORT in the firewall (firewalld) for the setup page."
    fi
}

close_firewall() {   # only the opening this script made
    [ -f "$FIREWALL_NOTE" ] || return 0
    case "$(cat "$FIREWALL_NOTE")" in
        ufw) ufw delete allow "$PORT/tcp" >/dev/null 2>&1 || true ;;
        firewalld) firewall-cmd --quiet --permanent --remove-port="$PORT/tcp" 2>/dev/null && firewall-cmd --quiet --reload || true ;;
    esac
    rm -f "$FIREWALL_NOTE"
}

write_unit() {   # $1 = file name, $2 = description, $3 = what to run
    cat > "$UNITS/$1.new" <<EOF
# Made by $APP/deploy/linux/caltopo-bridge.sh install. Running that again writes this file again.
[Unit]
Description=$2
Documentation=https://github.com/SECT0101/caltopo-tak-bridge
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=0

[Service]
User=$ACCOUNT
Group=$ACCOUNT
WorkingDirectory=$DATA
ExecStart=$3
Restart=always
RestartSec=60
UMask=0077
# It can change nothing on this computer except its own settings folder, and has no special rights.
NoNewPrivileges=yes
CapabilityBoundingSet=
ProtectSystem=strict
ReadWritePaths=$DATA
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
RestrictSUIDSGID=yes
RestrictRealtime=yes
RestrictNamespaces=yes
LockPersonality=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX AF_NETLINK

[Install]
WantedBy=multi-user.target
EOF
    chmod 644 "$UNITS/$1.new"
    mv -f "$UNITS/$1.new" "$UNITS/$1"
}

do_install() {
    need_root
    [ -d /run/systemd/system ] || die "This computer doesn't use systemd, which the bridge needs to run in the background. Use Docker instead (see the README)."
    [ -f "$SRC/caltopo_tak_bridge/__init__.py" ] && [ -f "$SRC/requirements.lock" ] \
        || die "The bridge's files aren't next to this script. Run it from the unzipped bridge folder:  sudo sh deploy/linux/caltopo-bridge.sh install"
    for p in "$APP" "$DATA"; do
        [ ! -L "$p" ] || die "$p is a link to somewhere else. The bridge doesn't use a link there, so nothing was changed. Remove it, then run this again."
        [ ! -e "$p" ] || [ -d "$p" ] || die "$p is a file, not a folder, so nothing was changed. Move it out of the way, then run this again."
    done
    version=$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$SRC/caltopo_tak_bridge/__init__.py")
    say "Installing CalTopo TAK Bridge ${version:-} ..."

    base=$(find_python) || { install_python || true; base=$(find_python) || true; }
    [ -n "$base" ] || die "Python 3.11 or newer, with its venv module, is needed. Install it with this computer's package manager (on Debian and Ubuntu: python3 and python3-venv, or on Ubuntu 22.04 python3.11 and python3.11-venv), then run this again."

    if ! id -u "$ACCOUNT" >/dev/null 2>&1; then
        nologin=$(command -v nologin || echo /usr/sbin/nologin)
        useradd --system --user-group --home-dir "$DATA" --no-create-home --shell "$nologin" "$ACCOUNT"
        say "Made the account $ACCOUNT for the bridge (it can't log in)."
    fi

    # Stopped while the code and its libraries are replaced, and started again at the end.
    systemctl stop "$BRIDGE_UNIT" "$PAGE_UNIT" 2>/dev/null || true

    say "Copying the bridge to $APP ..."
    install -d -m 755 "$APP" "$APP/deploy"
    chown root:root "$APP" "$APP/deploy"
    if [ "$SRC" != "$APP" ]; then
        for d in caltopo_tak_bridge caltopo_tak_setup deploy/linux; do
            rm -rf "${APP:?}/$d"
            cp -R "$SRC/$d" "$APP/$d"
        done
        for f in config.example.yaml LICENSE requirements.lock; do
            cp "$SRC/$f" "$APP/$f"
        done
    fi
    find "$APP" -path "$APP/venv" -prune -o -name __pycache__ -type d -prune -exec rm -rf {} +
    chown -R root:root "$APP"
    chmod -R u=rwX,go=rX "$APP"

    # The bridge's own Python folder, made again when the Python it came from is gone or isn't one only root can change.
    if [ -x "$PY" ] && ! { py_ok "$PY" && "$PY" -I -c 'import sys' 2>/dev/null; }; then
        say "Making the bridge's Python folder again, from $base ..."
        rm -rf "${APP:?}/venv"
    fi
    if [ ! -x "$PY" ]; then
        say "Making the bridge's own Python folder (venv) from $base ..."
        "$base" -I -m venv "$APP/venv" || die "Could not make the venv in $APP/venv."
    fi
    say "Installing what the bridge needs (exact versions, each checked against its hash)..."
    "$PY" -I -m pip install --quiet --disable-pip-version-check --no-cache-dir --require-hashes --no-deps \
        --only-binary=:all: -r "$APP/requirements.lock" \
        || die "pip couldn't install what the bridge needs. Check the internet connection, then run this again."
    # So the bridge's code is found wherever it runs from, with Python's -I (which ignores PYTHON* settings).
    site=$("$PY" -I -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')
    say "$APP" > "$site/caltopo-tak-bridge.pth"
    "$PY" -I -m compileall -q "$APP/caltopo_tak_bridge" "$APP/caltopo_tak_setup" >/dev/null
    chown -R root:root "$APP"
    chmod -R u=rwX,go=rX "$APP"

    mkdir -p "$DATA"
    chown "$ACCOUNT:$ACCOUNT" "$DATA"
    chmod 700 "$DATA"

    choose=yes
    if has_password; then
        ask_yes "The setup page already has a password. Choose a new one?" || choose=no
    fi
    if [ "$choose" = yes ]; then
        as_bridge "$PY" -I -m caltopo_tak_setup set-password -c "$CONFIG" \
            || die "The page password wasn't saved. Run this again to choose it."
    fi

    # Only this computer can open the page, unless other computers were allowed when it was first installed.
    # A page kept to this computer with set-password --listen 127.0.0.1 stays that way.
    if [ -f "$UNITS/$PAGE_UNIT" ]; then
        if grep -q -- "--listen 0.0.0.0" "$UNITS/$PAGE_UNIT"; then other=yes; else other=no; fi
    else
        other=no
        if ask_yes "Allow other computers on this network to open the setup page?"; then other=yes; fi
    fi
    listen=127.0.0.1
    if [ "$other" = yes ] && [ "$(saved_listen)" != "127.0.0.1" ]; then listen=0.0.0.0; fi
    [ "$listen" = 0.0.0.0 ] && [ ! -f "$FIREWALL_NOTE" ] && open_firewall

    write_unit "$BRIDGE_UNIT" "CalTopo TAK Bridge" "$PY -I -m caltopo_tak_bridge run -c $CONFIG"
    write_unit "$PAGE_UNIT" "CalTopo TAK Bridge setup page" \
        "$PY -I -m caltopo_tak_setup serve -c $CONFIG --port $PORT --listen $listen"
    systemctl daemon-reload
    systemctl enable --quiet "$BRIDGE_UNIT" "$PAGE_UNIT"
    systemctl restart "$BRIDGE_UNIT" "$PAGE_UNIT"
    sleep 3
    for u in "$BRIDGE_UNIT" "$PAGE_UNIT"; do
        systemctl is-active --quiet "$u" || die "$u didn't start. See why with:  sudo systemctl status $u"
    done

    say ""
    say "The bridge and its setup page are running in the background, and start with the computer from now on."
    say "Open the setup page at https://localhost:$PORT on this computer."
    [ "$listen" = 0.0.0.0 ] && say "From another computer: https://$(uname -n):$PORT"
    fingerprint
}

do_status() {
    need_root
    need_installed
    say "Bridge service: $(systemctl is-active "$BRIDGE_UNIT" 2>/dev/null || true)"
    say "Setup page service: $(systemctl is-active "$PAGE_UNIT" 2>/dev/null || true)"
    as_bridge "$PY" -I -c '
import json, sys, time
try:
    s = json.load(open(sys.argv[1], encoding="utf-8"))
except (OSError, ValueError):
    sys.exit(0)
age = int(time.time() - s.get("time", 0))
why = str(s.get("paused_why") or "")
if age > 30:
    print("Bridge: not running (last report %d seconds ago)" % age)
elif s.get("waiting"):
    print("Bridge: waiting for its settings: %s" % s.get("waiting"))
elif s.get("paused") and why and not why.startswith("stopped from the setup page"):
    print("Bridge: stopped. %s Or run restart." % why)
elif s.get("paused"):
    print("Bridge: stopped from the setup page (press Start there, or run restart)")
else:
    print("Bridge: running")
for name, t in (s.get("tak") or {}).items():
    print("  TAK %s: %s" % (name, "connected" if t.get("connected") else "not connected"))
for m in s.get("maps") or []:
    print(("  Map %s (%s): %s %s" % (m.get("title", ""), m.get("id", ""), m.get("state", ""), m.get("error") or "")).rstrip())
' "$DATA/status.json"
    fingerprint
    if [ -f "$DATA/logs/bridge.log" ]; then
        say ""
        as_bridge tail -n 15 "$DATA/logs/bridge.log"
    fi
}

do_restart() {
    need_root
    need_installed
    as_bridge rm -f "$DATA/bridge.stopped"
    systemctl restart "$BRIDGE_UNIT"
    say "Restarted."
}

do_uninstall() {
    need_root
    systemctl disable --now --quiet "$BRIDGE_UNIT" "$PAGE_UNIT" 2>/dev/null || true
    rm -f "$UNITS/$BRIDGE_UNIT" "$UNITS/$PAGE_UNIT"
    systemctl daemon-reload 2>/dev/null || true
    close_firewall
    rm -rf "$APP"
    say "The bridge and its setup page are stopped and removed, and no longer start with the computer."
    say "Its settings are kept in $DATA, so installing it again picks them up. To remove them too, delete that folder."
}

case "$CMD" in
    install) do_install ;;
    status) do_status ;;
    restart) do_restart ;;
    uninstall) do_uninstall ;;
    *) sed -n '2,15p' "$SELF" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
