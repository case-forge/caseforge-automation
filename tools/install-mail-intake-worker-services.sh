#!/usr/bin/env bash

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UNIT_SRC_DIR="$ROOT_DIR/deploy/systemd"
UNIT_DST_DIR="/etc/systemd/system"
SUDO=""
[ "$(id -u)" -ne 0 ] && SUDO="sudo"

CHECKOUT_OWNER_HOME="$(dirname "$ROOT_DIR")"

HOME_INDEPENDENT_UNITS=()

HOME_MUST_STAY_ROOT=(
    idemili-mail-intake-classifier.service
)

UNITS=(
    idemili-mail-intake-azure-queue.service
    idemili-mail-intake-classifier.service
    idemili-mail-intake-renewal.service
    idemili-mail-intake-renewal.timer
    idemili-email-print-archive-worker.service
    ikenga-calendar-finder-worker.service
    caseforge-startup-monitor.service
    caseforge-startup-monitor.timer
    ikenga-sos-to-court-draft-worker.service
    ikoro-tunnel-health.service
    ikoro-tunnel-health.timer
    ikenga-court-ws-check.service
    ikenga-court-ws-check.timer
    caseforge-qdrant-update.service
    caseforge-qdrant-update.timer
    idemili-mail-intake-reconcile.service
    idemili-mail-intake-reconcile.timer
    ndichie-hub-api.service
)

TIMER_DRIVEN_SERVICES=(
    idemili-mail-intake-renewal.service
    caseforge-startup-monitor.service
    ikoro-tunnel-health.service
    ikenga-court-ws-check.service
    caseforge-qdrant-update.service
    idemili-mail-intake-reconcile.service
)

_rebuild_enable_now() {
    ENABLE_NOW=()
    local u td skip
    for u in "${UNITS[@]}"; do
        case "$u" in
            *.timer) ENABLE_NOW+=("$u"); continue ;;
        esac
        skip=0
        for td in "${TIMER_DRIVEN_SERVICES[@]}"; do
            [ "$u" = "$td" ] && { skip=1; break; }
        done
        [ "$skip" -eq 0 ] && ENABLE_NOW+=("$u")
    done
}
_rebuild_enable_now

LIST_ONLY=0
NO_START=0
ONLY_UNITS=()
for arg in "$@"; do
    case "$arg" in
        --list) LIST_ONLY=1 ;;
        --no-start) NO_START=1 ;;
        --only=*) IFS=',' read -r -a ONLY_UNITS <<< "${arg#--only=}" ;;
        *) echo "Unknown arg: $arg" >&2; exit 2 ;;
    esac
done

if [ "${#ONLY_UNITS[@]}" -gt 0 ]; then
    FILTERED=()
    for want in "${ONLY_UNITS[@]}"; do
        found=0
        for u in "${UNITS[@]}"; do
            [ "$u" = "$want" ] && { FILTERED+=("$u"); found=1; break; }
        done
        if [ "$found" -eq 0 ]; then
            echo "[caseforge][ERROR] --only names '$want', which is not in this installer's UNITS list." >&2
            echo "Known units:" >&2
            printf '  %s\n' "${UNITS[@]}" >&2
            exit 2
        fi
    done
    UNITS=("${FILTERED[@]}")
    _rebuild_enable_now
    echo "[caseforge] --only: installing ${#UNITS[@]} unit(s): ${UNITS[*]}"
fi

echo "[caseforge] Repo root resolved to: $ROOT_DIR"
echo "[caseforge] Substituting /root/caseforge-automation -> $ROOT_DIR in each unit"
echo

TMP_STAGE="$(mktemp -d)"
trap 'rm -rf "$TMP_STAGE"' EXIT

for unit in "${UNITS[@]}"; do
    src="$UNIT_SRC_DIR/$unit"
    if [ ! -f "$src" ]; then
        echo "[caseforge][WARN] missing template: $unit — skipping"
        continue
    fi
    staged="$TMP_STAGE/$unit"
    sed "s#/root/caseforge-automation#${ROOT_DIR}#g" "$src" > "$staged"
    keep_root=0
    for kr_unit in "${HOME_MUST_STAY_ROOT[@]}"; do
        [ "$unit" = "$kr_unit" ] && { keep_root=1; break; }
    done
    if [ "$keep_root" -eq 1 ]; then
        echo "[caseforge] $unit: keeping HOME=/root (documented exception)"
    else
        sed -i "s#Environment=HOME=/root#Environment=HOME=${CHECKOUT_OWNER_HOME}#" "$staged"
    fi
    if [ "$LIST_ONLY" -eq 1 ]; then
        echo "=== $unit ==="
        diff -u "$src" "$staged" || true
        echo
        continue
    fi
    $SUDO install -m 0644 "$staged" "$UNIT_DST_DIR/$unit"
    echo "[caseforge] installed $UNIT_DST_DIR/$unit"
done

if [ "$LIST_ONLY" -eq 1 ]; then
    echo "[caseforge] --list mode: no files installed, no services started."
    exit 0
fi

CHECKOUT_OWNER="$(stat -c '%U' "$ROOT_DIR" 2>/dev/null || echo root)"
if [ "$CHECKOUT_OWNER" != "root" ]; then
    OPS_DB="$ROOT_DIR/ops/caseforge-ops.sqlite3"
    if [ -f "$OPS_DB" ]; then
        $SUDO chown "$CHECKOUT_OWNER":"$CHECKOUT_OWNER" "$OPS_DB" 2>/dev/null || true
        $SUDO chmod 664 "$OPS_DB" 2>/dev/null || true
        echo "[caseforge] ops DB handed to ${CHECKOUT_OWNER} so root units and ${CHECKOUT_OWNER} cron can share it"
    fi
fi

$SUDO systemctl daemon-reload
echo "[caseforge] daemon-reload done"

if [ "$NO_START" -eq 1 ]; then
    for u in "${ENABLE_NOW[@]}"; do
        $SUDO systemctl enable "$u"
        echo "[caseforge] enabled (not started) $u"
    done
    echo "[caseforge] --no-start: units enabled but not started. Start manually with: sudo systemctl start <unit>"
    exit 0
fi

for u in "${ENABLE_NOW[@]}"; do
    $SUDO systemctl enable --now "$u"
    echo "[caseforge] enabled + started $u"
done

echo
echo "[caseforge] Done. Check status with: systemctl status idemili-mail-intake-classifier.service idemili-mail-intake-azure-queue.service"
echo "[caseforge] NOTE: the classifier's models are the mail_triage and mail_escalation roles in runtime-data/model-roles.env (OpenRouter under ZDR). No Tailscale dependency."
echo "[caseforge]       To use the local llama.cpp backend instead, set CASEFORGE_MODEL_BACKEND_SMALL=llamacpp -- that needs"
echo "[caseforge]       Tailscale up and the local model server reachable."
