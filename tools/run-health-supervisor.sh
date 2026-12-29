#!/usr/bin/env bash

set -euo pipefail
write_job_stamp() { python3 tools/monitoring/job_stamp.py "$@" 2>/dev/null || return 0; }

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [[ -f "${CASEFORGE_LUKS_PATHS_FILE:-/etc/caseforge-automation/luks-paths.env}" ]]; then
  set -a
  source "${CASEFORGE_LUKS_PATHS_FILE:-/etc/caseforge-automation/luks-paths.env}"
  set +a
fi

if [[ -z "${CASEFORGE_OPS_DB:-}" ]]; then
  printf 'health supervisor is production-only and CASEFORGE_OPS_DB is not set here; nothing to do\n' >&2
  exit 0
fi

LOCK_FILE="$ROOT_DIR/telemetry/health-supervisor.lock"
LOG_FILE="$ROOT_DIR/telemetry/health-supervisor.log"
TUNNEL_TIMEOUT=4
SKIP_TUNNEL=0

usage() {
  cat <<'USAGE'
Usage: bash tools/run-health-supervisor.sh [--fast] [--skip-tunnel]

  --fast         Use shorter per-check service timeouts.
  --skip-tunnel  Run the ops supervisor only.
USAGE
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --fast)
      TUNNEL_TIMEOUT=2
      ;;
    --skip-tunnel)
      SKIP_TUNNEL=1
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      printf 'Unknown option: %s\n' "$1" >&2
      usage >&2
      exit 2
      ;;
  esac
  shift
done

mkdir -p "$ROOT_DIR/telemetry"

source "$ROOT_DIR/tools/lib/secrets.sh"
caseforge_load_secrets "$ROOT_DIR"


export CASEFORGE_RUNTIME_LABEL="${CASEFORGE_RUNTIME_LABEL:-health-supervisor-cron}"
export CASEFORGE_MODEL_LABEL="${CASEFORGE_MODEL_LABEL:-none}"
export CASEFORGE_TELEMETRY_ROOT="${CASEFORGE_TELEMETRY_ROOT:-$ROOT_DIR/telemetry}"

{
  flock -n 9 || {
    printf '[%s] health supervisor already running; skipped\n' "$(date -Is)"
    exit 0
  }

  cd "$ROOT_DIR"
  printf '[%s] health supervisor start skip_tunnel=%s timeout=%s\n' "$(date -Is)" "$SKIP_TUNNEL" "$TUNNEL_TIMEOUT"

  SUPERVISOR_FAILED=0
  if [[ "$SKIP_TUNNEL" -eq 0 ]]; then
    python3 tools/monitoring/tunnel_health.py --timeout "$TUNNEL_TIMEOUT" || SUPERVISOR_FAILED=1
  fi
  python3 tools/monitoring/crash_loop_guard.py --auto-stop || SUPERVISOR_FAILED=1
  python3 tools/monitoring/ops_supervisor.py || SUPERVISOR_FAILED=1
  printf '[%s] health supervisor complete (failed=%s)\n' "$(date -Is)" "$SUPERVISOR_FAILED"

  write_job_stamp health-supervisor "$([[ "$SUPERVISOR_FAILED" -eq 1 ]] && echo fail || echo ok)"
  if [[ -n "${CASEFORGE_HEALTHCHECKS_PING_BASE:-}" ]]; then
    HC_SUFFIX=""
    [[ "$SUPERVISOR_FAILED" -eq 1 ]] && HC_SUFFIX="/fail"
    curl -fsS -m 10 --retry 2 -o /dev/null \
      "${CASEFORGE_HEALTHCHECKS_PING_BASE}/health-supervisor${HC_SUFFIX}?create=1" 2>/dev/null || true
  fi
} 9>"$LOCK_FILE" >>"$LOG_FILE" 2>&1
