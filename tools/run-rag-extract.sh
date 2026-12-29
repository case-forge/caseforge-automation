#!/usr/bin/env bash

set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib/job-harness.sh"

caseforge_job_init rag-extract
caseforge_job_run "overnight rag extract" \
  nice -n 15 ionice -c 3 python3 tools/rag/overnight_rag_driver.py "$@"
