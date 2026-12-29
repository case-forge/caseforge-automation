#!/usr/bin/env bash

set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib/job-harness.sh"

QDRANT_MAINTENANCE_LOCK_WAIT=3600

caseforge_job_init qdrant-snapshot-backup --no-telemetry-root
caseforge_job_run "qdrant snapshot backup" \
  caseforge_with_shared_lock qdrant-maintenance "$QDRANT_MAINTENANCE_LOCK_WAIT" \
  python3 tools/rag/qdrant_snapshot_backup.py
