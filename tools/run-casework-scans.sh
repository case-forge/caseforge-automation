#!/usr/bin/env bash

set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib/job-harness.sh"
caseforge_job_init casework-scans --timeout 3600

export CASEFORGE_CASEWORK_SCANS_CMD="${CASEFORGE_CASEWORK_SCANS_CMD:-python3 -m onboarding.pipeline}"
caseforge_job_run "casework scans" bash -c 'cd tools && exec $CASEFORGE_CASEWORK_SCANS_CMD casework-scans'
