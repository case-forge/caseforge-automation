#!/usr/bin/env bash

set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib/job-harness.sh"

caseforge_job_init rag-index
caseforge_job_run "rag metadata index" python3 tools/rag/rag_indexer.py index "$@"
