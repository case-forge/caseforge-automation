#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib/job-harness.sh"

_DRY_RUN=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) _DRY_RUN=1; shift ;;
    *) printf 'nightly-maintenance: unknown option %s\n' "$1" >&2; exit 2 ;;
  esac
done

caseforge_job_init production-nightly-maintenance

_REBOOT_REQUIRED_FILE="${PRODUCTION_REBOOT_REQUIRED_FILE:-/var/run/reboot-required}"
_UPGRADE_CMD="${PRODUCTION_UPGRADE_CMD:-unattended-upgrade}"
_VENDOR_CONF="${PRODUCTION_VENDOR_APT_CONF:-/etc/apt/caseforge-nightly-vendor.conf}"
_REBOOT_DELAY="${PRODUCTION_NIGHTLY_REBOOT_DELAY:-2min}"
_LOCK_DIR="${PRODUCTION_NIGHTLY_LOCK_DIR:-$CASEFORGE_JOB_ROOT_DIR/telemetry}"
_MARKER="$_LOCK_DIR/production-nightly-reboot.marker"
_GUARDED_LOCKS="${PRODUCTION_NIGHTLY_GUARD_LOCKS:-production-deploy rag-extract rag-index graph-index-refresh qdrant-maintenance qdrant-snapshot-backup qdrant-docker-update clientdb-backup documenso-backup glitchtip-backup telemetry-backup repo-maintenance}"

_busy_job() {
  local name lock
  for name in $_GUARDED_LOCKS; do
    lock="$_LOCK_DIR/$name.lock"
    [[ -e "$lock" ]] || continue
    if ! ( flock -n 7 ) 7<"$lock" 2>/dev/null; then
      printf '%s\n' "$name"
      return 0
    fi
  done
  return 0
}

_reboot_command() {
  if [[ -n "${PRODUCTION_REBOOT_CMD:-}" ]]; then
    $PRODUCTION_REBOOT_CMD
  else
    systemd-run --on-active="$_REBOOT_DELAY" --unit=caseforge-nightly-reboot systemctl reboot
  fi
}

_confirm_previous_reboot() {
  [[ -f "$_MARKER" ]] || return 0
  local asked up_since
  asked="$(cat "$_MARKER")"
  up_since="$(${PRODUCTION_UPTIME_SINCE_CMD:-uptime -s} 2>/dev/null || true)"
  if [[ -n "$up_since" && "$(date -d "$up_since" +%s)" -gt "$(date -d "$asked" +%s)" ]]; then
    printf '[%s] previous reboot confirmed: asked at %s, up since %s\n' "$(date -Is)" "$asked" "$up_since"
  else
    printf '[%s] WARN: reboot asked at %s but the box has not restarted since\n' "$(date -Is)" "$asked"
  fi
  rm -f "$_MARKER"
}

_nightly_main() {
  _confirm_previous_reboot
  printf '[%s] installing pending security updates\n' "$(date -Is)"
  local -a vendor_env=()
  if [[ -r "$_VENDOR_CONF" ]]; then
    vendor_env=(env "APT_CONFIG=$_VENDOR_CONF")
  else
    printf '[%s] no vendor update list at %s; security updates only\n' "$(date -Is)" "$_VENDOR_CONF"
  fi
  "${vendor_env[@]}" "$_UPGRADE_CMD" || printf '[%s] WARN: %s exited non-zero; carrying on to the reboot check\n' "$(date -Is)" "$_UPGRADE_CMD"
  if [[ ! -e "$_REBOOT_REQUIRED_FILE" ]]; then
    printf '[%s] no reboot pending; nothing to do\n' "$(date -Is)"
    return 0
  fi
  local busy
  busy="$(_busy_job)"
  if [[ -n "$busy" ]]; then
    printf '[%s] reboot pending but %s is running; skipped, next night\n' "$(date -Is)" "$busy"
    return 0
  fi
  printf '[%s] reboot pending and no guarded job running; rebooting in %s\n' "$(date -Is)" "$_REBOOT_DELAY"
  date -Is >"$_MARKER"
  _reboot_command
}

if [[ "$_DRY_RUN" -eq 1 ]]; then
  printf 'dry-run: would run %s (security updates, plus the vendor list in %s when present)\n' "$_UPGRADE_CMD" "$_VENDOR_CONF"
  if [[ ! -e "$_REBOOT_REQUIRED_FILE" ]]; then
    echo "dry-run: no reboot pending; would do nothing"
  elif [[ -n "$(_busy_job)" ]]; then
    printf 'dry-run: reboot pending but %s is running; would skip\n' "$(_busy_job)"
  else
    printf 'dry-run: reboot pending and no guarded job running; would schedule a reboot in %s\n' "$_REBOOT_DELAY"
  fi
  exit 0
fi

caseforge_job_run "production nightly maintenance" _nightly_main
