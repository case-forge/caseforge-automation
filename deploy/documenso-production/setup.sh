#!/usr/bin/env bash
set -euo pipefail

DIR=/opt/caseforge-documenso
LUKS_MOUNT="${LUKS_MOUNT:-/mnt/encrypted-data}"
TSHOST=$(tailscale status --json | python3 -c "import json,sys; print(json.load(sys.stdin)['Self']['DNSName'].rstrip('.'))")
TSIP=$(tailscale ip -4)

echo "=== target: $TSHOST ($TSIP) ==="

if ! mountpoint -q "$LUKS_MOUNT"; then
  echo "REFUSING: $LUKS_MOUNT is not a mountpoint. Run roles/luks_data_volume first." >&2
  exit 1
fi

mkdir -p "$DIR"
umask 077

echo "=== 1. secrets ==="
if ! az account show >/dev/null 2>&1; then
  echo "REFUSING: no active 'az login' session on this box." >&2
  echo "Fetch the three secrets on a box with working az access instead and" >&2
  echo "place them at /tmp/.env, /tmp/seaweedfs-s3.json, /tmp/cert.p12 first, or run:" >&2
  echo "  az login --service-principal -u \$AZURE_CLIENT_ID -p \$AZURE_CLIENT_SECRET --tenant \$AZURE_TENANT_ID" >&2
  exit 1
fi

KV_NAME="${DOCUMENSO_KV_VAULT:-caseforge-prod-kv-01}"
az keyvault secret show --vault-name "$KV_NAME" --name documenso-env --query value -o tsv > "$DIR/.env"
RESEND_KEY="$(az keyvault secret show --vault-name "$KV_NAME" --name resend-api-key --query value -o tsv)"
test -n "$RESEND_KEY" || { echo "REFUSING: resend-api-key is empty -- Key Vault read failed silently." >&2; exit 1; }
RESEND_KEY="$RESEND_KEY" python3 - "$DIR/.env" <<'PY'
import os, re, sys
path = sys.argv[1]
text = open(path).read()
pattern = re.compile(r"^NEXT_PRIVATE_SMTP_PASSWORD=.*$", re.M)
if len(pattern.findall(text)) != 1:
    sys.exit("REFUSING: documenso-env must hold exactly one NEXT_PRIVATE_SMTP_PASSWORD line")
open(path, "w").write(pattern.sub(lambda _m: "NEXT_PRIVATE_SMTP_PASSWORD=" + os.environ["RESEND_KEY"], text))
PY
unset RESEND_KEY
az keyvault secret show --vault-name "$KV_NAME" --name documenso-s3-json --query value -o tsv > "$DIR/seaweedfs-s3.json"
az keyvault secret show --vault-name "$KV_NAME" --name documenso-signing-cert-b64 --query value -o tsv | base64 -d > "$DIR/cert.p12"

for f in .env seaweedfs-s3.json cert.p12; do
  test -s "$DIR/$f" || { echo "REFUSING: $DIR/$f is empty after fetch -- Key Vault read failed silently." >&2; exit 1; }
done
echo "secrets fetched, sizes: $(wc -c < "$DIR/.env") $(wc -c < "$DIR/seaweedfs-s3.json") $(wc -c < "$DIR/cert.p12")"

echo "=== 2. rewrite box-identity values for this host ==="
python3 - "$DIR/.env" "$TSHOST" <<'PY'
import re, sys
path, tshost = sys.argv[1], sys.argv[2]
s = open(path).read()
s = re.sub(r'^DOCUMENSO_TAILNET_HOST=.*$', f'DOCUMENSO_TAILNET_HOST={tshost}', s, flags=re.M)
s = re.sub(r'^DOCUMENSO_TAILNET_IP=.*$', 'DOCUMENSO_TAILNET_IP=host-gateway', s, flags=re.M)
if not re.search(r'^NEXT_PUBLIC_DISABLE_SIGNUP=', s, flags=re.M):
    s = s.rstrip('\n') + '\nNEXT_PUBLIC_DISABLE_SIGNUP=true\n'
open(path, 'w').write(s)
PY
echo "DOCUMENSO_TAILNET_BIND_IP=${TSIP}" >> "$DIR/.env"
echo "rewritten for $TSHOST (NEXT_PUBLIC_WEBAPP_URL / DOCUMENSO_S3_ENDPOINT left as fetched from Key Vault -- must be the public domain, not this box's tailnet hostname)"


echo "=== 3. tailscale TLS cert for this host (0644 -- see note above) ==="
tailscale cert --cert-file "$DIR/ts-cert.pem" --key-file "$DIR/ts-key.pem" "$TSHOST"
chmod 644 "$DIR/ts-cert.pem" "$DIR/ts-key.pem"

echo "=== 4. secret files, 0644 for the same reason ==="
chown 1001:65533 "$DIR/cert.p12"; chmod 444 "$DIR/cert.p12"
chmod 644 "$DIR/.env" "$DIR/seaweedfs-s3.json"

echo "=== 5. compose ==="
cp "$(dirname "${BASH_SOURCE[0]}")/docker-compose.yml" "$DIR/docker-compose.yml"

echo "=== 6. storage on the encrypted volume ==="
mkdir -p "$LUKS_MOUNT/documenso-pgdata" "$LUKS_MOUNT/documenso-seaweedfs"
chown 70:70 "$LUKS_MOUNT/documenso-pgdata"
sed -i "s#/mnt/encrypted-data#${LUKS_MOUNT}#g" "$DIR/docker-compose.yml"

echo "=== 7. up ==="
cd "$DIR" && docker compose up -d

echo "=== 8. wait for health ==="
for i in $(seq 1 40); do
  ST=$(docker inspect -f '{{.State.Health.Status}}' documenso-documenso-1 2>/dev/null || echo "")
  [ "$ST" = "healthy" ] && { echo "documenso healthy after ${i}0s"; break; }
  sleep 10
done

echo "=== 9. state ==="
docker ps --format '{{.Names}}\t{{.Status}}\t{{.Ports}}' | grep documenso
curl -s --max-time 10 http://127.0.0.1:${DOCUMENSO_HOST_PORT:-3000}/api/health; echo

echo "=== 10. bucket (first run only -- harmless if it already exists) ==="
docker compose exec seaweedfs sh -c 'echo "s3.bucket.create -name documenso" | weed shell' 2>&1 | tail -3

echo "=== confirm nothing bound to 0.0.0.0 ==="
ss -lntp | grep -E ":${DOCUMENSO_HOST_PORT:-3000}|:${SEAWEEDFS_S3_HOST_PORT:-8443}" || true
