#!/usr/bin/env bash


set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib/job-harness.sh"

QDRANT_MAINTENANCE_LOCK_WAIT=3600

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOCK_FILE="$ROOT_DIR/telemetry/qdrant-docker-update.lock"
LOG_FILE="$ROOT_DIR/telemetry/qdrant-docker-update.log"

mkdir -p "$ROOT_DIR/telemetry"

if ! command -v docker >/dev/null 2>&1; then
    printf '[%s] docker not installed on this box -- nothing to update\n' "$(date -Is)" >>"$LOG_FILE"
    exit 0
fi

if ! docker inspect caseforge-qdrant >/dev/null 2>&1; then
    printf '[%s] caseforge-qdrant container not found on this box -- nothing to update\n' "$(date -Is)" >>"$LOG_FILE"
    exit 0
fi

export CASEFORGE_RUNTIME_LABEL="${CASEFORGE_RUNTIME_LABEL:-qdrant-docker-update-cron}"
export CASEFORGE_MODEL_LABEL="${CASEFORGE_MODEL_LABEL:-none}"

{
  flock -n 9 || {
    printf '[%s] qdrant docker update already running; skipped\n' "$(date -Is)"
    exit 0
  }

  cd "$ROOT_DIR"
  source "$ROOT_DIR/tools/lib/secrets.sh"
  caseforge_load_secrets "$ROOT_DIR"
  printf '[%s] qdrant docker update start\n' "$(date -Is)"
  caseforge_with_shared_lock qdrant-maintenance "$QDRANT_MAINTENANCE_LOCK_WAIT" \
    python3 tools/rag/qdrant_docker_update.py --json
  printf '[%s] qdrant docker update complete (ok)\n' "$(date -Is)"
} 9>"$LOCK_FILE" >>"$LOG_FILE" 2>&1
