#!/usr/bin/env bash

set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib/job-harness.sh"
caseforge_job_init caseflow-sync-scan --timeout 10800

_NAME="caseflow sync scan"
_CMD="${CASEFORGE_SYNC_SCAN_CMD:-python3 -m onboarding.pipeline}"
_PAUSE="${CASEFORGE_SYNC_SCAN_PAUSE_SECONDS:-20}"
_BATCH=10

_fail() {
  printf '[%s] %s failed: %s\n' "$(date -Is)" "$_NAME" "$1"
  caseforge_job_hc_ping fail
  exit "${2:-1}"
}

caseforge_job_begin "$_NAME"
cd "$CASEFORGE_JOB_ROOT_DIR/tools"

if ! $_CMD sync-scan --help >/dev/null 2>&1; then
  _fail "the sync-scan subcommand is missing from the checked-out code; deploy the Caseflow sync scan first" 3
fi

_ok=0 _bad=0 _matters=0 _look=0
_out="$(mktemp)"
_err="$CASEFORGE_JOB_ROOT_DIR/telemetry/caseflow-sync-scan.stderr.log"
mkdir -p "$(dirname "$_err")"
( umask 077; : >"$_err" )
_rc=0
$_CMD sync-scan --all --batch "$_BATCH" --pause "$_PAUSE" --save --json >"$_out" 2>"$_err" || _rc=$?
if [[ "$_rc" -eq 0 ]]; then
  _counts="$(python3 -c 'import json,sys; r=json.load(open(sys.argv[1])); print(len(r), sum(1 for x in r if x.get("attention")))' "$_out" 2>/dev/null)" || _counts=""
  if [[ -n "$_counts" ]]; then
    read -r _n _a <<<"$_counts"
    _matters=$_n; _look=$_a
    if [[ "$_n" -gt 0 ]]; then _ok=1; else _bad=1; fi
  else
    _bad=1
  fi
else
  _bad=1
fi
rm -f "$_out"

printf '[%s] %s outcome: ok=%s failed=%s matters=%s needing-a-look=%s\n' \
  "$(date -Is)" "$_NAME" "$_ok" "$_bad" "$_matters" "$_look"
[[ "$_bad" -eq 0 ]] || _fail "the scan did not complete; its error text is in telemetry/caseflow-sync-scan.stderr.log"
caseforge_job_end "$_NAME"
