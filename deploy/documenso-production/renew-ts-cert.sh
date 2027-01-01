#!/usr/bin/env bash
set -euo pipefail
DIR="${DOCUMENSO_DIR:-/opt/caseforge-documenso}"
cd "$DIR"
host="$(tailscale status --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))')"
new="$(mktemp -d "$DIR/.ts-cert.XXXXXX")"
trap 'rm -rf "$new"' EXIT
tailscale cert --min-validity 720h --cert-file "$new/cert.pem" --key-file "$new/key.pem" "$host" >/dev/null 2>&1
openssl x509 -noout -checkend 604800 -in "$new/cert.pem" >/dev/null || { echo "the certificate Tailscale gave runs out within a week" >&2; exit 1; }
if cmp -s "$new/cert.pem" ts-cert.pem; then
  echo "certificate unchanged: $(openssl x509 -noout -enddate -in ts-cert.pem)"
  exit 0
fi
cat "$new/key.pem" > ts-key.pem
cat "$new/cert.pem" > ts-cert.pem
chmod 644 ts-cert.pem ts-key.pem
docker compose restart seaweedfs >/dev/null 2>&1
for _ in $(seq 1 24); do
  [ "$(docker inspect -f '{{.State.Health.Status}}' documenso-seaweedfs-1 2>/dev/null)" = healthy ] && { echo "certificate renewed: $(openssl x509 -noout -enddate -in ts-cert.pem)"; exit 0; }
  sleep 5
done
echo "certificate renewed, but the file store is not healthy after two minutes" >&2
exit 1
