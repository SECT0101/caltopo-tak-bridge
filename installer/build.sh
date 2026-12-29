#!/bin/bash
# Builds the release downloads from the committed code (HEAD), into dist/:
#
#   CalTopo-TAK-Bridge-<version>.zip            a Windows or Linux computer (the CaltopoTakBridge folder)
#   CalTopo-TAK-Bridge-<version>-docker.zip     Docker, for any TAK Server (the caltopo-tak-bridge folder)
#   CalTopo-TAK-Bridge-<version>-infra-TAK.zip  infra-TAK: install-caltopo-bridge-infratak-<version>.sh
#
# Each zip has docs/README.TXT in it.
set -euo pipefail
cd "$(dirname "$0")/.."

TRIED='10.5.1-alpha and 10.5.2-alpha'      # the infra-TAK versions the installer was tried on

VERSION=$(git show HEAD:caltopo_tak_bridge/__init__.py | sed -n 's/^__version__ = "\(.*\)"$/\1/p')
[ -n "$VERSION" ] || { echo "no __version__ in caltopo_tak_bridge/__init__.py" >&2; exit 1; }
MOD=$(git show HEAD:deploy/infra-tak/modules/caltopo.py)
TAG=$(sed -nE "s/^TAG = '([^']+)'.*/\1/p" <<<"$MOD")
SHA=$(sed -nE "s/^SHA = '([0-9a-f]{40})'.*/\1/p" <<<"$MOD")
[ "$TAG" = "v$VERSION" ] || { echo "the module's TAG is '$TAG', not v$VERSION" >&2; exit 1; }
[ -n "$SHA" ] || { echo "the module has no SHA pinned" >&2; exit 1; }
[ "$(git rev-parse -q --verify "refs/tags/$TAG^{commit}" || true)" = "$SHA" ] \
  || { echo "tag $TAG isn't commit $SHA here" >&2; exit 1; }

OUT=dist
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
rm -rf "$OUT"; mkdir -p "$OUT"
git archive --format=tar HEAD | tar -x -C "$WORK" --one-top-level=src
SRC="$WORK/src"
python3 - "$SRC/docs/README.TXT" "$WORK/README.TXT" <<'PYEOF'
import sys
text = open(sys.argv[1], encoding='utf-8', newline='').read().replace('\r\n', '\n')
open(sys.argv[2], 'w', encoding='utf-8', newline='').write(text.replace('\n', '\r\n'))
PYEOF

# --- the infra-TAK installer -------------------------------------------------------------------------------
mkdir -p "$WORK/payload"
cp "$SRC/deploy/infra-tak/modules/caltopo.py" "$SRC/deploy/infra-tak/templates/caltopo.html" \
   "$SRC/deploy/infra-tak/static/logos/caltopo-bridge-logo.png" "$SRC/installer/infratak-caltopo.patch" \
   "$SRC/installer/infratak_hooks.py" "$WORK/payload/"
INSTALLER="install-caltopo-bridge-infratak-$VERSION.sh"
sed -e "s/@VERSION@/$VERSION/g" -e "s/@TAG@/$TAG/" -e "s/@SHA@/$SHA/" -e "s/@TRIED@/$TRIED/g" \
    "$SRC/installer/install-infratak-head.sh" > "$WORK/$INSTALLER"
(cd "$WORK/payload" && tar -czf - --owner=0 --group=0 --mtime=@0 --sort=name \
   caltopo.py caltopo.html caltopo-bridge-logo.png infratak-caltopo.patch infratak_hooks.py | base64 -w 76) >> "$WORK/$INSTALLER"
bash -n "$WORK/$INSTALLER"
! grep -a -q '@[A-Z_]*@' <(sed '/^__PAYLOAD_BELOW__$/q' "$WORK/$INSTALLER")

# --- the zips --------------------------------------------------------------------------------------------
python3 - "$SRC" "$WORK" "$OUT" "$VERSION" "$INSTALLER" <<'PYEOF'
import os, sys, zipfile
src, work, out, version, installer = sys.argv[1:]

def add_tree(z, top, base, names):
    for name in names:
        path = os.path.join(base, name)
        if os.path.isdir(path):
            for root, dirs, files in os.walk(path):
                dirs[:] = sorted(d for d in dirs if d != '__pycache__')
                for f in sorted(files):
                    full = os.path.join(root, f)
                    add_file(z, full, top + os.path.relpath(full, base))
        else:
            add_file(z, path, top + name)

def add_file(z, path, arcname):
    info = zipfile.ZipInfo(arcname, date_time=(2026, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = (0o755 if arcname.endswith('.sh') else 0o644) << 16
    with open(path, 'rb') as fh:
        z.writestr(info, fh.read())

code = ['caltopo_tak_bridge', 'caltopo_tak_setup', 'config.example.yaml', 'LICENSE', 'requirements.lock']
with zipfile.ZipFile(os.path.join(out, f'CalTopo-TAK-Bridge-{version}.zip'), 'w') as z:
    add_tree(z, 'CaltopoTakBridge/', src, code + ['deploy/windows', 'deploy/linux'])
    add_file(z, os.path.join(work, 'README.TXT'), 'CaltopoTakBridge/README.TXT')
with zipfile.ZipFile(os.path.join(out, f'CalTopo-TAK-Bridge-{version}-docker.zip'), 'w') as z:
    add_tree(z, 'caltopo-tak-bridge/', src, code + ['Dockerfile', 'docker-compose.yml', '.dockerignore'])
    add_file(z, os.path.join(work, 'README.TXT'), 'caltopo-tak-bridge/README.TXT')
with zipfile.ZipFile(os.path.join(out, f'CalTopo-TAK-Bridge-{version}-infra-TAK.zip'), 'w') as z:
    add_file(z, os.path.join(work, installer), installer)
    add_file(z, os.path.join(work, 'README.TXT'), 'README.TXT')
PYEOF
echo "Built CalTopo TAK Bridge $VERSION ($TAG = ${SHA:0:7}) in $OUT/:"
(cd "$OUT" && ls -l)
