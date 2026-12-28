#!/usr/bin/env bash
# Throwaway test certificates for the local test TAK receiver (tools/test_tak_receiver.py).
# Not for a real TAK Server: there, the TAK admin issues the bridge's certificates.
set -euo pipefail
OUT="${1:-certs}"
mkdir -p "$OUT"; cd "$OUT"
openssl req -x509 -newkey rsa:2048 -nodes -keyout tak-ca.key -out tak-ca.pem -days 30 -subj "/CN=Test TAK CA" \
  -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign" 2>/dev/null
mk() { # name cn extensions
  openssl req -newkey rsa:2048 -nodes -keyout "$1.key" -out "$1.csr" -subj "/CN=$2" 2>/dev/null
  printf "%s" "${3:-}" > "$1.ext"
  openssl x509 -req -in "$1.csr" -CA tak-ca.pem -CAkey tak-ca.key -CAcreateserial -out "$1.pem" -days 30 ${3:+-extfile "$1.ext"} 2>/dev/null
  rm -f "$1.csr" "$1.ext"
}
mk takserver localhost "subjectAltName=DNS:localhost,IP:127.0.0.1
extendedKeyUsage=serverAuth"
for c in caltopo caltopo-tracks; do mk "$c" "$c" "extendedKeyUsage=clientAuth"; done
chmod 600 *.key
echo "test certificates written to $(pwd)"
