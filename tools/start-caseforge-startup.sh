#!/usr/bin/env bash

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

LOCK_FILE="$ROOT_DIR/telemetry/start-caseforge-startup.lock"
SCORECARD_DIR="$ROOT_DIR/telemetry/startup-scorecards"
AI_RESPONSES_DIR="$ROOT_DIR/telemetry/ai-cron-responses"
SUBSCRIPTION_RENEW_LOG="$ROOT_DIR/telemetry/graph-subscription-renewal.log"
LOG_PREFIX="[caseforge-startup]"

log()  { echo "$LOG_PREFIX $*"; }
warn() { echo "$LOG_PREFIX [WARN] $*" >&2; }

DRY_RUN=0
for arg in "$@"; do
    if [ "$arg" = "--dry-run" ]; then
        DRY_RUN=1
        break
    fi
done

mkdir -p "$ROOT_DIR/telemetry"
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
    log "Another startup run is still active — skipping this scheduled run"
    exit 0
fi

if [ -z "${GRAPH_MAIL_CLIENT_ID:-}" ]; then
    source "$ROOT_DIR/tools/lib/secrets.sh"
    caseforge_load_secrets "$ROOT_DIR"
    if [ -z "${GRAPH_MAIL_CLIENT_ID:-}" ]; then
        warn "No credentials available. Sign in to Azure (az login), then run this again."
        exit 1
    fi
fi

export AZURE_CONFIG_DIR="${AZURE_CONFIG_DIR:-$ROOT_DIR/.secrets/azure-cli}"
export CASEFORGE_RUNTIME_LABEL="${CASEFORGE_RUNTIME_LABEL:-caseforge-startup}"
export CASEFORGE_MODEL_LABEL="${CASEFORGE_MODEL_LABEL:-claude-sonnet-5}"
export CASEFORGE_TELEMETRY_ROOT="${CASEFORGE_TELEMETRY_ROOT:-$ROOT_DIR/telemetry}"
mkdir -p "$AZURE_CONFIG_DIR"
chmod 700 "$AZURE_CONFIG_DIR" 2>/dev/null || true

mkdir -p /dev/shm/caseforge
chmod 700 /dev/shm/caseforge 2>/dev/null || true

if [ -z "${LOCAL_SQLITE_PATH:-}" ] && [ "${CASEFORGE_SQL_BACKEND:-}" = "local" ] && [ -f "$ROOT_DIR/clients/caseforge-clientdb.sqlite" ]; then
    export LOCAL_SQLITE_PATH="$ROOT_DIR/clients/caseforge-clientdb.sqlite"
    log "Using local SQLite client DB (CASEFORGE_SQL_BACKEND=local): $LOCAL_SQLITE_PATH"
fi

renew_graph_subscription() {
    local label="$1"
    local url_var="$2"
    shift 2

    if [ -z "${!url_var:-}" ]; then
        log "Skipping $label subscription renewal ($url_var not set)"
        return 0
    fi

    log "Renewing $label Graph subscriptions"
    {
        printf '\n[%s] %s\n' "$(date -Is)" "$label"
        "$@"
    } >> "$SUBSCRIPTION_RENEW_LOG" 2>&1 || {
        warn "$label subscription renewal failed; see $SUBSCRIPTION_RENEW_LOG"
        return 0
    }
}

if [ "$DRY_RUN" -eq 1 ]; then
    log "Dry run: skipping Graph subscription renewal"
else
    renew_graph_subscription "mail-intake" "CASEFORGE_MAIL_INTAKE_WEBHOOK_URL" \
        python3 -m tools.mail_intake renew-subscriptions
    renew_graph_subscription "email-print-archive" "CASEFORGE_EMAIL_PRINT_WEBHOOK_URL" \
        python3 "$ROOT_DIR/tools/agents/email_print_archive.py" renew-subscriptions
    renew_graph_subscription "calendar-finder" "CASEFORGE_CALENDAR_FINDER_WEBHOOK_URL" \
        python3 -m tools.calendar_finder renew-subscriptions
fi

sql_backend() {
    python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import clientdb_sql; print(clientdb_sql.configured_backend())' \
        "$ROOT_DIR/tools" 2>/dev/null | tail -n 1 || true
}

sql_warmup() {
    python3 - <<'PYEOF'
import os, sys, time
last_error = None
for attempt in range(1, 4):
    try:
        tools_dir = os.path.join(os.getcwd(), "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        from clientdb_sql import get_connection  # type: ignore
        with get_connection() as conn:
            conn.execute("SELECT 1").fetchone()
        raise SystemExit(0)
    except Exception as exc:
        last_error = exc
        if attempt < 3:
            time.sleep(10 * attempt)
print(f"SQL warm-up failed: {last_error}", file=sys.stderr)
raise SystemExit(1)
PYEOF
}

warm_sql() {
    local backend
    backend="$(sql_backend)"
    case "$backend" in
        sqlite)
            log "SQLite DB: ${LOCAL_SQLITE_PATH:-clients/caseforge-clientdb.sqlite (CASEFORGE_SQL_BACKEND=local)} — no warmup needed"
            return 0
            ;;
        postgres)
            log "Warming SQL (Postgres, caseforge-clientdb)"
            ;;
        sqlserver-local)
            log "Warming SQL (local)"
            ;;
        *)
            warn "No SQL configured (LOCAL_SQLITE_PATH, CASEFORGE_CLIENTDB_PG_URL, LOCAL_SQL_CONNECTION_STRING all unset)"
            return 0
            ;;
    esac
    if ! sql_warmup; then
        warn "SQL warm-up failed; continuing so Graph/startup health can report the failure"
    fi
}

warm_sql

log "Running startup monitor"
SCORECARD_PATH_FILE=$(mktemp)

if [ "$#" -eq 0 ]; then
    python3 "$ROOT_DIR/tools/startup/startup_monitor.py" --auto --model cron \
        --output-scorecard-path "$SCORECARD_PATH_FILE"
else
    python3 "$ROOT_DIR/tools/startup/startup_monitor.py" "$@" \
        --output-scorecard-path "$SCORECARD_PATH_FILE"
fi

SCORECARD_PATH=$(cat "$SCORECARD_PATH_FILE" 2>/dev/null || echo "")
rm -f "$SCORECARD_PATH_FILE"

log "Running operational supervisor"
if ! python3 "$ROOT_DIR/tools/monitoring/ops_supervisor.py"; then
    warn "Operational supervisor failed; continuing startup"
fi

if [ "$DRY_RUN" -eq 1 ]; then
    log "Dry run: skipping urgent-hearing AI review"
    log "Startup wrapper complete"
    exit 0
fi

if [ -z "$SCORECARD_PATH" ] || [ ! -f "$SCORECARD_PATH" ]; then
    SCORECARD_PATH=$(ls -t "$SCORECARD_DIR"/scorecard-*.json 2>/dev/null | head -1 || echo "")
fi

SAME_DAY=0
HIGH=0
if [ -n "$SCORECARD_PATH" ] && [ -f "$SCORECARD_PATH" ]; then
    SAME_DAY=$(python3 -c "import json,sys; d=json.load(open(sys.argv[1])); print(d.get('hearing_tranches',{}).get('same_day',0))" "$SCORECARD_PATH" 2>/dev/null || echo 0)
    HIGH=$(python3 -c "import json,sys; d=json.load(open(sys.argv[1])); print(d.get('hearing_tranches',{}).get('high',0))" "$SCORECARD_PATH" 2>/dev/null || echo 0)
fi

if [ "$SAME_DAY" -gt 0 ] || [ "$HIGH" -gt 0 ]; then
    log "Urgent hearings detected (same_day=$SAME_DAY high=$HIGH) — triggering AI review"
    mkdir -p "$AI_RESPONSES_DIR"
    RESPONSE_FILE="$AI_RESPONSES_DIR/$(date +%Y-%m-%d-%H).md"

    STARTUP_SUMMARY=$(python3 - "$SCORECARD_PATH" 2>/dev/null << 'PYEOF'
import json, sys
try:
    d = json.load(open(sys.argv[1]))
    tranches = d.get('hearing_tranches', {})
    sub = d.get('sub_results', {})
    print(f'Startup: {sum(1 for v in sub.values() if v.get("success"))} steps succeeded')
    print(f'Hearing watch: same_day={tranches.get("same_day",0)} high={tranches.get("high",0)} normal={tranches.get("normal",0)} low={tranches.get("low",0)}')
    excluded = d.get('casework_excluded_hearings') or []
    if excluded:
        print(f'Background casework excluded: {len(excluded)} client(s), not named here')
except Exception as e:
    print(f'Could not read scorecard: {e}')
PYEOF
    )

    PROMPT="CaseForge Automation startup ran at $(date). $STARTUP_SUMMARY

There are urgent hearing items. Review the To Do list for today's and upcoming high-priority hearings, surface any items that need action (counsel not booked, bundle not ready, client not called), and update the To Do list accordingly.

Do not create or update To Do tasks, counsel drafts, or other background casework for any client counted as Background casework excluded; they are not named in this prompt, so do not widen the search to find them.

Success means urgent/high-priority hearing risks are surfaced from the supplied startup evidence without widening into unrelated matter discovery. If evidence is missing, mark it for review instead of guessing.

Be concise — bullet points only."

    EVIDENCE_STATE_FILE="$AI_RESPONSES_DIR/.last-review-evidence"
    if python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import model_backend; raise SystemExit(0 if model_backend.review_is_unchanged(sys.argv[2], sys.argv[3]) else 1)' \
        "$ROOT_DIR/tools" "$EVIDENCE_STATE_FILE" "$STARTUP_SUMMARY" 2>/dev/null; then
        log "Urgent-hearing evidence unchanged since the last review today — skipping AI review"
    else
    PROMPT_FILE="$(mktemp)"
    printf '%s' "$PROMPT" > "$PROMPT_FILE"

    {
        echo "# CaseForge cron — $(date)"
        echo "Scorecard: $SCORECARD_PATH"
        echo ""
    } >> "$RESPONSE_FILE"

    if python3 - "$ROOT_DIR/tools" "$PROMPT_FILE" "$RESPONSE_FILE" <<'PYEOF'
import sys

sys.path.insert(0, sys.argv[1])
import model_backend

prompt = open(sys.argv[2], encoding="utf-8").read()
text = model_backend.run_single_shot(
    model_backend.ROLE_URGENT_REVIEW,
    prompt,
    reasoning="medium",
    route_reason="startup-monitor-urgent-review",
)
if not text:
    raise SystemExit(1)
with open(sys.argv[3], "a", encoding="utf-8") as fh:
    fh.write(text)
    fh.write("\n")
PYEOF
    then
        log "AI review succeeded — response written to $RESPONSE_FILE"
        python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import model_backend; model_backend.remember_review(sys.argv[2], sys.argv[3])' \
            "$ROOT_DIR/tools" "$EVIDENCE_STATE_FILE" "$STARTUP_SUMMARY" 2>/dev/null || true
    else
        warn "AI review failed (backend + fallback chain exhausted) — no AI review this run"
    fi
    rm -f "$PROMPT_FILE"
    fi

else
    log "No urgent items (same_day=$SAME_DAY high=$HIGH) — skipping AI trigger"
fi

log "Startup wrapper complete"

if [ -n "${CASEFORGE_HEALTHCHECKS_PING_BASE:-}" ]; then
    curl -fsS -m 10 --retry 2 -o /dev/null \
        "${CASEFORGE_HEALTHCHECKS_PING_BASE}/startup-monitor?create=1" 2>/dev/null || true
fi
