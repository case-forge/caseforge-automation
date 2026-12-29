#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib/job-harness.sh"

caseforge_job_init glitchtip-backup --no-telemetry-root
caseforge_job_run "glitchtip backup" python3 tools/glitchtip/backup.py
