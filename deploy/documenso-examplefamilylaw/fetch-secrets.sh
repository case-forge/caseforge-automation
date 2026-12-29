#!/usr/bin/env bash

set -euo pipefail

VAULT="${DOCUMENSO_KV_VAULT:-caseforge-prod-kv-01}"
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

umask 077

az keyvault secret show --vault-name "$VAULT" --name documenso-examplefamilylaw-env \
  --query value -o tsv > "$DIR/.env"

az keyvault secret show --vault-name "$VAULT" --name documenso-examplefamilylaw-s3-json \
  --query value -o tsv > "$DIR/seaweedfs-s3.json"

sudo rm -f "$DIR/cert.p12"
az keyvault secret show --vault-name "$VAULT" --name documenso-signing-cert-b64 \
  --query value -o tsv | base64 -d > "$DIR/cert.p12"

sudo chown 1001:65533 "$DIR/cert.p12"
sudo chmod 400 "$DIR/cert.p12"
chmod 600 "$DIR/.env" "$DIR/seaweedfs-s3.json"

echo "documenso-examplefamilylaw secrets materialised in $DIR (.env, seaweedfs-s3.json, cert.p12)"
