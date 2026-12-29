#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib/job-harness.sh"

_DEPLOY_COMPONENT=""
_DEPLOY_AUTO=0
_DEPLOY_FULL="${CASEFORGE_DEPLOY_FULL:-0}"
_DEPLOY_TARGET=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --auto) _DEPLOY_AUTO=1; shift ;;
    --full) _DEPLOY_FULL=1; shift ;;
    --component) _DEPLOY_COMPONENT="${2:-}"; shift 2 || { echo "--component needs a name" >&2; exit 2; } ;;
    *) printf 'deploy: unknown option %s\n' "$1" >&2; exit 2 ;;
  esac
done
if [[ -n "$_DEPLOY_COMPONENT" && ! "$_DEPLOY_COMPONENT" =~ ^[a-z0-9-]+$ ]]; then
  echo "deploy: invalid component name" >&2
  exit 2
fi
_STATUS_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
_STATUS_STARTED="$(date -Is)"
_STATUS_COMMIT=""
_deploy_status() {
  local file="$_STATUS_ROOT/telemetry/deploy-status.json" tmp
  tmp="$file.$$"
  mkdir -p "$_STATUS_ROOT/telemetry" 2>/dev/null || return 0
  printf '{"stage":"%s","detail":"%s","commit":"%s","started":"%s","at":"%s"}\n' \
    "$1" "${2:-}" "$_STATUS_COMMIT" "$_STATUS_STARTED" "$(date -Is)" >"$tmp" 2>/dev/null && mv -f "$tmp" "$file" 2>/dev/null || true
}

_auto_note() {
  local state="$_STATUS_ROOT/telemetry/auto-deploy.state"
  [[ -f "$state" && "$(cat "$state" 2>/dev/null)" == "$1" ]] && return 0
  printf '%s' "$1" >"$state"
  printf '[%s] auto deploy: %s\n' "$(date -Is)" "$1" >>"$_STATUS_ROOT/telemetry/production-deploy.log"
}

_hold_alert() {
  local marker="$_STATUS_ROOT/telemetry/auto-deploy.held-alerted" text
  [[ -f "$marker" && "$(cat "$marker" 2>/dev/null)" == "$1" ]] && return 0
  printf '%s' "$1" >"$marker" 2>/dev/null || return 0
  text="Production deploy is HELD at ${1:0:9}: it changes $2. $3 commit(s) wait behind it. To release, on production: bash tools/run-production-deploy.sh (one command: it pulls, applies any pending migrations, then restarts). Otherwise the 04:15 run releases it."
  if [[ -n "${CASEFORGE_DEPLOY_HOLD_ALERT_CMD:-}" ]]; then
    "$CASEFORGE_DEPLOY_HOLD_ALERT_CMD" "$text" >/dev/null 2>&1 || true
  else
    ( cd "$_STATUS_ROOT" && timeout 200 python3 tools/load_kv_secrets.py exec -- python3 tools/monitoring/telegram_secretary_alert.py --ops "$text" ) >/dev/null 2>&1 &
  fi
  return 0
}

_auto_check() {
  local root="$_STATUS_ROOT" ref="${CASEFORGE_DEPLOY_GREEN_REF:-deploy/green}" out green marker deployed patterns held
  local failing="$_STATUS_ROOT/telemetry/auto-deploy.remote-failing"
  mkdir -p "$root/telemetry"
  if [[ -f "$root/telemetry/deploy.hold" ]]; then
    _auto_note "held by telemetry/deploy.hold: nothing deploys from the timer until that file is removed"
    exit 0
  fi
  if ! out="$(git -C "$root" ls-remote --heads origin "$ref" 2>/dev/null)"; then
    local now first
    now="$(date +%s)"
    [[ -f "$failing" ]] || printf '%s' "$now" >"$failing"
    first="$(cat "$failing" 2>/dev/null || echo "$now")"
    if [[ $((now - first)) -ge 600 && ! -f "$failing.alerted" ]]; then
      : >"$failing.alerted"
      _auto_note "the remote has not answered for ten minutes; auto deploy cannot see what is green"
      exit 1
    fi
    exit 0
  fi
  rm -f "$failing" "$failing.alerted"
  green="${out%%[[:space:]]*}"
  if [[ -z "$green" ]]; then
    _auto_note "the remote has no $ref branch yet: nothing to deploy from the timer"
    exit 0
  fi
  marker="$(git -C "$root" rev-parse --absolute-git-dir)/caseforge-deployed-sha"
  deployed="$( [[ -f "$marker" ]] && cat "$marker" || git -C "$root" rev-parse HEAD )"
  if [[ -f "$root/telemetry/auto-deploy.failed-sha" && "$(cat "$root/telemetry/auto-deploy.failed-sha" 2>/dev/null)" == "$green" ]]; then
    _auto_note "the deploy of ${green:0:9} failed and is not retried; it waits for the next green commit or a person (see this log above)"
    exit 0
  fi
  [[ "$green" == "$deployed" ]] && exit 0
  git -C "$root" fetch --quiet origin "+refs/heads/$ref:refs/remotes/origin/$ref" 2>/dev/null || exit 0
  [[ "$(git -C "$root" rev-list --count "$deployed..$green" 2>/dev/null)" == "0" ]] && exit 0
  patterns="$(git -C "$root" show "$green:deploy/auto-deploy-hold.txt" 2>/dev/null | grep -vE '^[[:space:]]*(#|$)' || true)"
  if [[ -n "$patterns" ]]; then
    held="$(git -C "$root" diff --name-only "$deployed" "$green" 2>/dev/null | grep -E -f <(printf '%s\n' "$patterns") | head -3 | tr '\n' ' ' || true)"
    if [[ -n "$held" ]]; then
      _STATUS_COMMIT="$green"
      _deploy_status held "a person deploys this one: ${held% }"
      _auto_note "HELD at ${green:0:9}: it changes ${held% } (deploy/auto-deploy-hold.txt); a person runs tools/run-production-deploy.sh, which also applies pending migrations"
      _hold_alert "$green" "${held% }" "$(git -C "$root" rev-list --count "$deployed..$green" 2>/dev/null || echo "?")"
      exit 0
    fi
  fi
  rm -f "$root/telemetry/auto-deploy.held-alerted"
  _DEPLOY_TARGET="$green"
}
if [[ "${CASEFORGE_DEPLOY_ANY_HOST:-0}" != "1" ]] && ! systemctl is-enabled --quiet caseforge-auto-deploy.timer 2>/dev/null; then
  echo "deploy: this box is not set up to deploy (caseforge-auto-deploy.timer is not enabled here); nothing was pulled or restarted" >&2
  exit 3
fi

if [[ "$_DEPLOY_AUTO" -eq 1 ]]; then
  [[ -z "$_DEPLOY_COMPONENT" ]] || { echo "deploy: --auto and --component do not go together" >&2; exit 2; }
  _auto_check
fi

_DEPLOY_SLUG=""
[[ -n "$_DEPLOY_COMPONENT" ]] && _DEPLOY_SLUG="component-deploy"
caseforge_job_init "${_DEPLOY_SLUG:-production-deploy}"

_SETTLE_SECONDS="${CASEFORGE_PRODUCTION_DEPLOY_SETTLE_SECONDS:-10}"

_refresh_secrets_from_kv() {
  local env_file="$CASEFORGE_JOB_ROOT_DIR/.secrets/caseforge-env"
  local before_hash after_hash
  before_hash="$( [[ -f "$env_file" ]] && sha256sum "$env_file" | cut -d' ' -f1 || echo "absent" )"

  if ! python3 tools/load_kv_secrets.py --save; then
    printf '[%s] WARN: secrets refresh (load_kv_secrets.py --save) FAILED -- .secrets/caseforge-env not updated\n' "$(date -Is)"
    return 1
  fi

  if [[ ! -f "$env_file" ]]; then
    printf '[%s] WARN: secrets refresh reported success but %s still does not exist\n' "$(date -Is)" "$env_file"
    return 1
  fi

  after_hash="$(sha256sum "$env_file" | cut -d' ' -f1)"
  local changed="unchanged"
  [[ "$before_hash" != "$after_hash" ]] && changed="changed"
  printf '[%s] secrets refreshed: %s, mtime now %s\n' "$(date -Is)" "$changed" "$(date -Is -r "$env_file")"
}

_persistent_service_units() {
  local repo_root="$1"
  local svc type restart wantedby name
  for svc in "$repo_root"/deploy/systemd/*.service; do
    [[ -f "$svc" ]] || continue
    type="$(grep -m1 '^Type=' "$svc" | cut -d= -f2 || true)"
    restart="$(grep -m1 '^Restart=' "$svc" | cut -d= -f2 || true)"
    wantedby="$(grep -m1 '^WantedBy=' "$svc" | cut -d= -f2 || true)"
    if [[ "$type" != "oneshot" && -n "$restart" && "$restart" != "no" && -n "$wantedby" ]]; then
      name="$(basename "$svc" .service)"
      if systemctl is-enabled --quiet "$name" 2>/dev/null; then
        printf '%s\n' "$name"
      fi
    fi
  done
}

_nextjs_app_dir_for_unit() {
  local unit="$1" repo_root="$2"
  local svc workdir
  svc="$repo_root/deploy/systemd/$unit.service"
  [[ -f "$svc" ]] || return 1
  workdir="$(grep -m1 '^WorkingDirectory=' "$svc" | cut -d= -f2- || true)"
  [[ -n "$workdir" && -f "$workdir/package.json" ]] || return 1
  grep -q '"next"' "$workdir/package.json" || return 1
  printf '%s\n' "$workdir"
}

_rebuild_nextjs_app() {
  local dir="$1"
  local build_script="${2:-build}"
  local lock_hash_file
  lock_hash_file="$(git -C "$dir" rev-parse --absolute-git-dir)/caseforge-deploy-lock-hash-$(basename "$dir")"
  local current_hash before_hash
  current_hash="$(sha256sum "$dir/package-lock.json" 2>/dev/null | cut -d' ' -f1 || true)"
  before_hash="$( [[ -f "$lock_hash_file" ]] && cat "$lock_hash_file" || echo "" )"

  if [[ ! -d "$dir/node_modules" ]] || { [[ -n "$current_hash" ]] && [[ "$current_hash" != "$before_hash" ]]; }; then
    printf '[%s] %s: package-lock.json changed or node_modules missing -- npm ci\n' "$(date -Is)" "$dir"
    if ! (cd "$dir" && npm ci --ignore-scripts); then
      printf '[%s] WARN: npm ci failed in %s -- not building or restarting this unit\n' "$(date -Is)" "$dir"
      return 1
    fi
    [[ -n "$current_hash" ]] && printf '%s' "$current_hash" > "$lock_hash_file"
  fi

  printf '[%s] %s: npm run %s\n' "$(date -Is)" "$dir" "$build_script"
  if ! (cd "$dir" && npm run "$build_script"); then
    if grep -q "\"${build_script}:webpack\"" "$dir/package.json"; then
      printf '[%s] WARN: npm run %s failed in %s -- retrying once with %s:webpack\n' "$(date -Is)" "$build_script" "$dir" "$build_script"
      if (cd "$dir" && npm run "${build_script}:webpack"); then
        return 0
      fi
      printf '[%s] WARN: npm run %s:webpack failed in %s -- not restarting this unit\n' "$(date -Is)" "$build_script" "$dir"
      return 1
    fi
    printf '[%s] WARN: npm run %s failed in %s -- not restarting this unit\n' "$(date -Is)" "$build_script" "$dir"
    return 1
  fi
}

_DEPLOY_WHY=""
_why() { _DEPLOY_WHY="$1"; }

_apply_migrations() {
  local tool="$CASEFORGE_JOB_ROOT_DIR/tools/sql/run_migrations.py" status names out rc=0 line
  [[ -f "$tool" ]] || { printf '[%s] migrations: runner not in this checkout -- skipped\n' "$(date -Is)"; return 0; }
  if ! status="$(python3 "$tool" --status 2>&1)"; then
    printf '[%s] migrations: could not read the status, so nothing was applied and nothing will restart:\n%s\n' "$(date -Is)" "$status"
    _why "migration status could not be read; nothing restarted"
    return 1
  fi
  names="$(awk '/pending/ {print $1}' <<<"$status" | tr '\n' ' ')"
  if [[ -z "${names// /}" ]]; then
    printf '[%s] migrations: none pending\n' "$(date -Is)"
    return 0
  fi
  printf '[%s] migrations: pending %s-- applying before any restart\n' "$(date -Is)" "$names"
  out="$(python3 "$tool" 2>&1)" || rc=$?
  while IFS= read -r line; do
    [[ -n "$line" ]] && printf '[%s] migrations: %s\n' "$(date -Is)" "$line"
  done <<<"$out"
  if [[ "$rc" -ne 0 ]]; then
    printf '[%s] migrations: FAILED (rc=%s); nothing restarted, the deploy stops here\n' "$(date -Is)" "$rc"
    _why "a migration failed; nothing restarted"
    return 1
  fi
  printf '[%s] migrations: applied %s\n' "$(date -Is)" "$names"
}

_sync_unit_files() {
  local mode="$1" tool="$CASEFORGE_JOB_ROOT_DIR/tools/maintenance/unit_sync.py"
  if [[ ! -f "$tool" ]]; then
    printf '[%s] unit-sync tool not present in this checkout -- skipping unit file comparison\n' "$(date -Is)"
    return 0
  fi
  python3 "$tool" "--$mode"
}

_MODULE_UNITS=()
_sync_modules() {
  local tool="$CASEFORGE_JOB_ROOT_DIR/tools/maintenance/module_sync.py" out rc=0 line
  _MODULE_UNITS=()
  [[ -f "$tool" && -f "$CASEFORGE_JOB_ROOT_DIR/deploy/modules.json" ]] || return 0
  out="$(python3 "$tool" --apply 2>&1)" || rc=1
  while IFS= read -r line; do
    [[ -n "$line" ]] || continue
    if [[ "$line" == "RESTART "* ]]; then
      _MODULE_UNITS+=("${line#RESTART }")
    else
      printf '[%s] %s\n' "$(date -Is)" "$line"
    fi
  done <<<"$out"
  return "$rc"
}

_restart_module_units() {
  local unit rc=0
  [[ "${#_MODULE_UNITS[@]}" -gt 0 ]] || return 0
  printf '[%s] modules moved, restarting: %s\n' "$(date -Is)" "${_MODULE_UNITS[*]}"
  for unit in "${_MODULE_UNITS[@]}"; do
    systemctl restart "$unit" || printf '[%s] WARN: systemctl restart %s itself failed\n' "$(date -Is)" "$unit"
  done
  sleep "$_SETTLE_SECONDS"
  for unit in "${_MODULE_UNITS[@]}"; do
    if systemctl is-active --quiet "$unit"; then
      printf '[%s] %s active\n' "$(date -Is)" "$unit"
    else
      printf '[%s] %s NOT ACTIVE after restart+%ss settle\n' "$(date -Is)" "$unit" "$_SETTLE_SECONDS"
      rc=1
    fi
  done
  return "$rc"
}

_EXPORT_BOARD_SERVER_CHANGED=0
_sync_export_board() {
  local src="$CASEFORGE_JOB_ROOT_DIR/products/export-board" dest="${EXPORT_BOARD_APP_DIR:-/opt/export-board}"
  local file rel changed=() failed=0
  _EXPORT_BOARD_SERVER_CHANGED=0
  if [[ ! -d "$dest" ]]; then
    printf '[%s] export board: %s does not exist on this box -- skipping the copy\n' "$(date -Is)" "$dest"
    return 0
  fi
  if [[ ! -f "$src/server.py" ]]; then
    printf '[%s] export board: %s is not in this checkout -- skipping the copy\n' "$(date -Is)" "$src/server.py"
    return 0
  fi
  for file in "$src/server.py" "$src"/static/*; do
    [[ -f "$file" ]] || continue
    rel="${file#"$src"/}"
    if [[ -f "$dest/$rel" ]] && cmp -s "$file" "$dest/$rel"; then
      continue
    fi
    if install -D -m 0644 "$file" "$dest/$rel"; then
      changed+=("$rel")
      [[ "$rel" == "server.py" ]] && _EXPORT_BOARD_SERVER_CHANGED=1
    else
      printf '[%s] WARN: export board: could not install %s into %s\n' "$(date -Is)" "$rel" "$dest"
      failed=1
    fi
  done
  if [[ "${#changed[@]}" -eq 0 ]]; then
    printf '[%s] export board: copy in %s unchanged\n' "$(date -Is)" "$dest"
  else
    printf '[%s] export board: updated %s in %s\n' "$(date -Is)" "${changed[*]}" "$dest"
  fi
  return "$failed"
}

_restart_export_board_if_server_changed() {
  local unit="caseforge-export-board"
  [[ "$_EXPORT_BOARD_SERVER_CHANGED" -eq 1 ]] || return 0
  if ! systemctl is-enabled --quiet "$unit" 2>/dev/null; then
    printf '[%s] export board: server.py changed but %s is not enabled on this box -- not restarting it\n' "$(date -Is)" "$unit"
    return 0
  fi
  systemctl restart "$unit" || printf '[%s] WARN: systemctl restart %s itself failed\n' "$(date -Is)" "$unit"
  sleep "$_SETTLE_SECONDS"
  if systemctl is-active --quiet "$unit"; then
    printf '[%s] %s active\n' "$(date -Is)" "$unit"
    return 0
  fi
  printf '[%s] %s NOT ACTIVE after restart+%ss settle\n' "$(date -Is)" "$unit" "$_SETTLE_SECONDS"
  return 1
}

_deploy_trigger() {
  local who
  if [[ -n "${SSH_CONNECTION:-}" ]]; then
    who="${SUDO_USER:-${USER:-unknown}} over ssh from ${SSH_CONNECTION%% *}"
  elif [[ -n "${INVOCATION_ID:-}" ]]; then
    who="a systemd unit (scheduled)"
  else
    who="${SUDO_USER:-${USER:-unknown}} at a terminal"
  fi
  printf '[%s] deploy triggered by %s\n' "$(date -Is)" "$who"
}

_unit_base_url() {
  local unit="$1" repo_root="$2" svc line host port
  svc="$repo_root/deploy/systemd/$unit.service"
  [[ -f "$svc" ]] || return 1
  line="$(grep -m1 '^ExecStart=' "$svc" || true)"
  host="$(printf '%s' "$line" | grep -oE -- '-H [^ ]+' | head -1 | cut -d' ' -f2 | tr -d "'" || true)"
  port="$(printf '%s' "$line" | grep -oE -- '-p [0-9]+' | head -1 | cut -d' ' -f2 || true)"
  [[ -n "$host" && -n "$port" ]] || return 1
  printf 'http://%s:%s\n' "$host" "$port"
}

_served_commit() {
  local base="$1" body
  body="$(curl -fsS --max-time 5 "$base/api/version" 2>/dev/null)" || return 0
  printf '%s' "$body" | python3 -c 'import json,sys
try:
    c = json.load(sys.stdin).get("commit")
except Exception:
    c = None
print(c if isinstance(c, str) and len(c) == 40 else "")' 2>/dev/null || true
}

_verify_served_commits() {
  local head="$1" rebuilt="$2" kept="$3" unit base got attempt bad=0 app_dir
  local retries="${CASEFORGE_DEPLOY_VERSION_RETRIES:-6}" wait_s="${CASEFORGE_DEPLOY_VERSION_WAIT_SECONDS:-5}"
  for unit in $kept; do
    printf '[%s] %s kept on previous build\n' "$(date -Is)" "$unit"
  done
  for unit in $rebuilt; do
    got=""
    app_dir="$(_nextjs_app_dir_for_unit "$unit" "$CASEFORGE_JOB_ROOT_DIR" || true)"
    if [[ -z "$app_dir" || ! -f "$app_dir/scripts/write-build-commit.mjs" ]]; then
      printf '[%s] %s not checked (its build does not record a commit)\n' "$(date -Is)" "$unit"
      continue
    fi
    if base="$(_unit_base_url "$unit" "$CASEFORGE_JOB_ROOT_DIR")"; then
      for ((attempt = 1; attempt <= retries; attempt++)); do
        got="$(_served_commit "$base")"
        [[ "$got" == "$head" ]] && break
        [[ "$attempt" -lt "$retries" ]] && sleep "$wait_s"
      done
    fi
    if [[ "$got" == "$head" ]]; then
      printf '[%s] %s %s ok\n' "$(date -Is)" "$unit" "$got"
    else
      printf '[%s] %s %s DIFFERS (deployed %s)\n' "$(date -Is)" "$unit" "${got:-unknown}" "$head"
      bad=1
    fi
  done
  return "$bad"
}

caseforge_job_run_deploy() {
  cd "$CASEFORGE_JOB_ROOT_DIR"
  _deploy_trigger

  if [[ -n "$(git status --porcelain)" ]]; then
    printf '[%s] refusing to pull: working tree is dirty, leaving it alone\n' "$(date -Is)"
    _why "working tree is dirty; nothing pulled"
    return 1
  fi

  if [[ "$(git rev-parse --abbrev-ref HEAD)" != "main" ]]; then
    printf '[%s] refusing to deploy: the checkout is on %s, not main\n' "$(date -Is)" "$(git rev-parse --abbrev-ref HEAD)"
    _why "checkout is not on main; nothing changed"
    return 1
  fi

  local before_sha after_sha
  before_sha="$(git rev-parse HEAD)"

  if [[ -n "$_DEPLOY_TARGET" ]]; then
    if ! git merge --ff-only "$_DEPLOY_TARGET" >/dev/null; then
      printf '[%s] cannot fast-forward to the green commit %s. No restart.\n' "$(date -Is)" "$_DEPLOY_TARGET"
      _why "cannot fast-forward to the green commit; nothing restarted"
      return 1
    fi
  elif ! git pull --ff-only origin main; then
    printf '[%s] git pull --ff-only failed -- not fast-forward, or network/auth error. No restart.\n' "$(date -Is)"
    _why "git pull failed (not fast-forward, or network/auth); nothing restarted"
    return 1
  fi

  after_sha="$(git rev-parse HEAD)"
  if [[ -z "$_DEPLOY_TARGET" && "$after_sha" != "$(git rev-parse -q --verify refs/remotes/origin/main)" ]]; then
    printf '[%s] refusing to deploy: after the pull the checkout is at %s, not at the fetched tip of main\n' "$(date -Is)" "$after_sha"
    return 1
  fi
  if [[ -z "$_DEPLOY_TARGET" ]]; then
    local green_line green_sha
    green_line="$(git ls-remote --heads origin "${CASEFORGE_DEPLOY_GREEN_REF:-deploy/green}" 2>/dev/null || true)"
    green_sha="${green_line%%[[:space:]]*}"
    if [[ -n "$green_sha" ]]; then
      git fetch --quiet origin "+refs/heads/${CASEFORGE_DEPLOY_GREEN_REF:-deploy/green}:refs/remotes/origin/${CASEFORGE_DEPLOY_GREEN_REF:-deploy/green}" 2>/dev/null || true
      if git cat-file -e "$green_sha^{commit}" 2>/dev/null && [[ "$(git rev-list --count "$after_sha..$green_sha" 2>/dev/null || echo 0)" != "0" ]]; then
        printf '[%s] the published copy has not caught up: green is %s, main is %s. Nothing deployed.\n' "$(date -Is)" "$green_sha" "$after_sha"
        _why "the published copy is behind the green commit ${green_sha:0:9}; nothing deployed, try again once CI has published it"
        return 1
      fi
    fi
  fi
  _STATUS_COMMIT="$after_sha"
  _deploy_status running "pulled"

  local secrets_refreshed=1
  _refresh_secrets_from_kv || secrets_refreshed=0

  local marker deployed_sha=""
  marker="$(git rev-parse --absolute-git-dir)/caseforge-deployed-sha"
  [[ -f "$marker" ]] && deployed_sha="$(cat "$marker")"

  if [[ "$before_sha" == "$after_sha" ]]; then
    if [[ -z "$deployed_sha" ]]; then
      printf '%s' "$after_sha" > "$marker"
      deployed_sha="$after_sha"
      printf '[%s] no deploy marker yet: recording %s as the deployed commit\n' "$(date -Is)" "$after_sha"
    fi
    if [[ "$deployed_sha" == "$after_sha" ]]; then
      printf '[%s] already up to date at %s -- no restart needed\n' "$(date -Is)" "$after_sha"
      local unit_check_ok=1 export_sync_ok=1 module_sync_ok=1 migrations_ok=1
      if [[ "$secrets_refreshed" -eq 1 ]]; then
        _apply_migrations || migrations_ok=0
      fi
      _sync_unit_files check || unit_check_ok=0
      _sync_export_board || export_sync_ok=0
      _restart_export_board_if_server_changed || export_sync_ok=0
      _sync_modules || module_sync_ok=0
      _restart_module_units || module_sync_ok=0
      if [[ "$secrets_refreshed" -eq 0 || "$unit_check_ok" -eq 0 || "$export_sync_ok" -eq 0 || "$module_sync_ok" -eq 0 || "$migrations_ok" -eq 0 ]]; then
        [[ -n "$_DEPLOY_WHY" ]] || _why "a sync step needs attention (see the deploy log)"
        return 1
      fi
      return 0
    fi
    printf '[%s] checkout is at %s but the last deploy was %s (pulled without a deploy) -- deploying now\n' "$(date -Is)" "$after_sha" "$deployed_sha"
    before_sha="$deployed_sha"
  fi

  if [[ "$secrets_refreshed" -eq 0 ]]; then
    printf '[%s] refusing to restart: secrets refresh failed -- restarting now would bring services up on stale credentials\n' "$(date -Is)"
    _why "secrets refresh failed; nothing restarted"
    return 1
  fi

  _apply_migrations || return 1

  printf '[%s] pulled %s -> %s, restarting persistent services\n' "$(date -Is)" "$before_sha" "$after_sha"

  local plan="ALL" changed="" changed_known=0
  if [[ "$_DEPLOY_FULL" != "1" && -f "$CASEFORGE_JOB_ROOT_DIR/$_COMPONENT_TOOL" && -f "$CASEFORGE_JOB_ROOT_DIR/deploy/components.json" ]]; then
    if changed="$(git diff --name-only "$before_sha" "$after_sha" 2>/dev/null)"; then
      changed_known=1
      plan="$(printf '%s\n' "$changed" | python3 "$_COMPONENT_TOOL" --changed - --restart-plan 2>/dev/null)" || { plan="ALL"; changed_known=0; }
    fi
  fi
  if [[ "$plan" == "ALL" ]]; then
    printf '[%s] plan: every persistent unit restarts\n' "$(date -Is)"
  else
    printf '[%s] plan: only the changed components restart (%s)\n' "$(date -Is)" "${plan//$'\n'/ }"
  fi

  local unit_sync_ok=1
  _sync_unit_files apply || unit_sync_ok=0

  local export_sync_ok=1
  _sync_export_board || export_sync_ok=0

  local module_sync_ok=1
  _sync_modules || module_sync_ok=0

  local all_units=()
  while IFS= read -r unit; do
    all_units+=("$unit")
  done < <(_persistent_service_units "$CASEFORGE_JOB_ROOT_DIR")

  if [[ "${#all_units[@]}" -eq 0 ]]; then
    printf '[%s] WARN: no persistent service units derived -- restarting nothing, check the derivation logic itself\n' "$(date -Is)"
    return 1
  fi

  local units=() rebuilt_units=() kept_units=() left_units=()
  local unit app_dir build_script rel build_dir
  for unit in "${all_units[@]}"; do
    if app_dir="$(_nextjs_app_dir_for_unit "$unit" "$CASEFORGE_JOB_ROOT_DIR")"; then
      build_script=build
      build_dir=".next"
      if grep -q 'npm run start:demo' "$CASEFORGE_JOB_ROOT_DIR/deploy/systemd/$unit.service"; then
        build_script=build:demo
        build_dir=".next-demo"
      fi
      rel="${app_dir#"$CASEFORGE_JOB_ROOT_DIR"/}"
      if [[ "$changed_known" -eq 1 && -d "$app_dir/$build_dir" ]] && ! grep -q "^$rel/" <<<"$changed"; then
        if grep -qxF "deploy/systemd/$unit.service" <<<"$changed"; then
          units+=("$unit")
        else
          left_units+=("$unit")
        fi
        continue
      fi
      _deploy_status building "$unit"
      if ! _rebuild_nextjs_app "$app_dir" "$build_script"; then
        kept_units+=("$unit")
        continue
      fi
      rebuilt_units+=("$unit")
    elif [[ "$plan" != "ALL" ]] && ! grep -qxF "$unit" <<<"$plan"; then
      left_units+=("$unit")
      continue
    fi
    units+=("$unit")
  done
  local module_unit
  for module_unit in "${_MODULE_UNITS[@]}"; do
    if ! printf '%s\n' "${units[@]:-}" | grep -qxF "$module_unit"; then
      units+=("$module_unit")
    fi
  done
  if [[ "${#left_units[@]}" -gt 0 ]]; then
    printf '[%s] unchanged, left running: %s\n' "$(date -Is)" "${left_units[*]}"
  fi

  if [[ "${#units[@]}" -eq 0 ]]; then
    if [[ "${#kept_units[@]}" -gt 0 ]]; then
      printf '[%s] WARN: every candidate unit was dropped (rebuild failures) -- restarting nothing\n' "$(date -Is)"
      return 1
    fi
    printf '%s' "$after_sha" > "$marker"
    if [[ "$unit_sync_ok" -eq 0 || "$export_sync_ok" -eq 0 || "$module_sync_ok" -eq 0 ]]; then
      printf '[%s] deploy to %s: nothing needed a restart, but a sync step needs attention (see lines above)\n' "$(date -Is)" "$after_sha"
      return 1
    fi
    printf '[%s] deploy to %s complete, nothing needed a restart\n' "$(date -Is)" "$after_sha"
    return 0
  fi

  printf '[%s] restarting %s unit(s): %s\n' "$(date -Is)" "${#units[@]}" "${units[*]}"
  _deploy_status restarting "${#units[@]} unit(s)"
  for unit in "${units[@]}"; do
    systemctl restart "$unit" || printf '[%s] WARN: systemctl restart %s itself failed\n' "$(date -Is)" "$unit"
  done

  sleep "$_SETTLE_SECONDS"
  _deploy_status verifying "${#units[@]} unit(s)"

  local failed=()
  for unit in "${units[@]}"; do
    if systemctl is-active --quiet "$unit"; then
      printf '[%s] %s active\n' "$(date -Is)" "$unit"
    else
      printf '[%s] %s NOT ACTIVE after restart+%ss settle\n' "$(date -Is)" "$unit" "$_SETTLE_SECONDS"
      failed+=("$unit")
    fi
  done

  if [[ "${#failed[@]}" -gt 0 ]]; then
    printf '[%s] deploy to %s complete WITH FAILURES: %s\n' "$(date -Is)" "$after_sha" "${failed[*]}"
    return 1
  fi

  if [[ "${#kept_units[@]}" -gt 0 ]]; then
    _verify_served_commits "$after_sha" "${rebuilt_units[*]:-}" "${kept_units[*]:-}" || true
    printf '[%s] deploy to %s INCOMPLETE: the build failed for %s, which still serves its previous build\n' "$(date -Is)" "$after_sha" "${kept_units[*]}"
    return 1
  fi

  if ! _verify_served_commits "$after_sha" "${rebuilt_units[*]:-}" "${kept_units[*]:-}"; then
    printf '[%s] deploy to %s: units active, but a rebuilt unit does not serve this commit (see DIFFERS above)\n' "$(date -Is)" "$after_sha"
    return 1
  fi

  printf '%s' "$after_sha" > "$marker"
  if [[ "$unit_sync_ok" -eq 0 ]]; then
    printf '[%s] deploy to %s: units active, but unit file sync needs attention (see unit-sync lines above)\n' "$(date -Is)" "$after_sha"
    return 1
  fi
  if [[ "$export_sync_ok" -eq 0 ]]; then
    printf '[%s] deploy to %s: units active, but the export board copy could not be updated (see export board lines above)\n' "$(date -Is)" "$after_sha"
    return 1
  fi
  if [[ "$module_sync_ok" -eq 0 ]]; then
    printf '[%s] deploy to %s: units active, but a module could not be put on its pinned commit (see module lines above)\n' "$(date -Is)" "$after_sha"
    return 1
  fi

  printf '[%s] deploy to %s complete, all %s unit(s) active\n' "$(date -Is)" "$after_sha" "${#units[@]}"
}

_COMPONENT_TOOL="tools/maintenance/affected_components.py"

_component_restart_and_check() {
  local unit
  _COMPONENT_FAILED=()
  for unit in "$@"; do
    systemctl restart "$unit" || printf '[%s] WARN: systemctl restart %s itself failed\n' "$(date -Is)" "$unit"
  done
  sleep "$_SETTLE_SECONDS"
  for unit in "$@"; do
    if systemctl is-active --quiet "$unit"; then
      printf '[%s] %s active\n' "$(date -Is)" "$unit"
    else
      printf '[%s] %s NOT ACTIVE after restart+%ss settle\n' "$(date -Is)" "$unit" "$_SETTLE_SECONDS"
      _COMPONENT_FAILED+=("$unit")
    fi
  done
}

_component_roll_back() {
  local prev="$1" sync="$2"
  shift 2
  local unit app_dir build_script
  printf '[%s] rolling back to %s\n' "$(date -Is)" "$prev"
  if ! git reset --hard "$prev" >/dev/null; then
    printf '[%s] WARN: reset to %s failed -- the checkout is still on the new commit\n' "$(date -Is)" "$prev"
    return 1
  fi
  if [[ "$sync" == "export-board" ]]; then
    _sync_export_board || true
  fi
  for unit in "$@"; do
    if app_dir="$(_nextjs_app_dir_for_unit "$unit" "$CASEFORGE_JOB_ROOT_DIR")"; then
      build_script=build
      grep -q 'npm run start:demo' "$CASEFORGE_JOB_ROOT_DIR/deploy/systemd/$unit.service" && build_script=build:demo
      _rebuild_nextjs_app "$app_dir" "$build_script" || printf '[%s] WARN: rebuild at %s failed for %s\n' "$(date -Is)" "$prev" "$unit"
    fi
  done
  _component_restart_and_check "$@"
  [[ "${#_COMPONENT_FAILED[@]}" -eq 0 ]]
}

_run_component_deploy() {
  cd "$CASEFORGE_JOB_ROOT_DIR"
  _deploy_trigger
  local comp="$_DEPLOY_COMPONENT" kind sync before_sha after_sha unit app_dir build_script
  local units=() candidates=() rebuilt=()

  exec 7>"$CASEFORGE_JOB_ROOT_DIR/telemetry/production-deploy.lock"
  if ! flock -w 900 7; then
    printf '[%s] COMPONENT %s: FAILED the whole-checkout deploy holds its lock; nothing was changed\n' "$(date -Is)" "$comp"
    return 1
  fi

  if ! kind="$(python3 "$_COMPONENT_TOOL" --kind "$comp" 2>&1)"; then
    printf '[%s] COMPONENT %s: FAILED unknown component (%s)\n' "$(date -Is)" "$comp" "$kind"
    return 1
  fi
  if [[ "$kind" != "production" ]]; then
    printf '[%s] COMPONENT %s: FAILED is of kind %s, not a host component; nothing to do here\n' "$(date -Is)" "$comp" "$kind"
    return 1
  fi

  if [[ -n "$(git status --porcelain)" ]]; then
    printf '[%s] COMPONENT %s: FAILED working tree is dirty, leaving it alone\n' "$(date -Is)" "$comp"
    return 1
  fi
  if [[ "$(git rev-parse --abbrev-ref HEAD)" != "main" ]]; then
    printf '[%s] COMPONENT %s: FAILED the checkout is on %s, not main; nothing was changed\n' "$(date -Is)" "$comp" "$(git rev-parse --abbrev-ref HEAD)"
    return 1
  fi
  before_sha="$(git rev-parse HEAD)"
  if ! git pull --ff-only origin main; then
    printf '[%s] COMPONENT %s: FAILED pull --ff-only failed (not fast-forward, or network/auth); no restart\n' "$(date -Is)" "$comp"
    return 1
  fi
  after_sha="$(git rev-parse HEAD)"
  if [[ "$after_sha" != "$(git rev-parse -q --verify refs/remotes/origin/main)" ]]; then
    printf '[%s] COMPONENT %s: FAILED after the pull the checkout is at %s, not at the fetched tip of main\n' "$(date -Is)" "$comp" "$after_sha"
    return 1
  fi

  if ! _refresh_secrets_from_kv; then
    printf '[%s] COMPONENT %s: FAILED secrets refresh failed; refusing to restart onto stale credentials\n' "$(date -Is)" "$comp"
    return 1
  fi

  sync="$(python3 "$_COMPONENT_TOOL" --deploy-key "$comp" sync 2>/dev/null || true)"
  while IFS= read -r unit; do
    [[ -n "$unit" ]] && candidates+=("$unit")
  done < <(python3 "$_COMPONENT_TOOL" --units "$comp")
  for unit in "${candidates[@]:-}"; do
    [[ -n "$unit" ]] || continue
    if systemctl is-enabled --quiet "$unit" 2>/dev/null; then
      units+=("$unit")
    else
      printf '[%s] %s is not enabled on this box -- not restarting it\n' "$(date -Is)" "$unit"
    fi
  done

  local sync_ok=1 unit_sync_ok=1
  _sync_unit_files apply || unit_sync_ok=0
  if [[ "$sync" == "export-board" ]]; then
    _sync_export_board || sync_ok=0
  fi

  if [[ "${#units[@]}" -eq 0 ]]; then
    printf '[%s] COMPONENT %s: DEPLOYED at %s (pulled; no unit to restart on this box)\n' "$(date -Is)" "$comp" "$after_sha"
    [[ "$sync_ok" -eq 1 && "$unit_sync_ok" -eq 1 ]]
    return
  fi

  local build_failed=()
  for unit in "${units[@]}"; do
    if app_dir="$(_nextjs_app_dir_for_unit "$unit" "$CASEFORGE_JOB_ROOT_DIR")"; then
      build_script=build
      grep -q 'npm run start:demo' "$CASEFORGE_JOB_ROOT_DIR/deploy/systemd/$unit.service" && build_script=build:demo
      if _rebuild_nextjs_app "$app_dir" "$build_script"; then
        rebuilt+=("$unit")
      else
        build_failed+=("$unit")
      fi
    fi
  done

  local failed=()
  if [[ "${#build_failed[@]}" -eq 0 ]]; then
    printf '[%s] restarting %s unit(s): %s\n' "$(date -Is)" "${#units[@]}" "${units[*]}"
    _component_restart_and_check "${units[@]}"
    failed=("${_COMPONENT_FAILED[@]:-}")
  else
    printf '[%s] build failed for %s: not restarting\n' "$(date -Is)" "${build_failed[*]}"
    failed=("${build_failed[@]}")
  fi

  if [[ "${#failed[@]}" -gt 0 && -n "${failed[0]}" ]]; then
    if [[ "$before_sha" == "$after_sha" ]]; then
      printf '[%s] COMPONENT %s: FAILED at %s (%s); nothing older to roll back to\n' "$(date -Is)" "$comp" "$after_sha" "${failed[*]}"
      return 1
    fi
    if _component_roll_back "$before_sha" "$sync" "${units[@]}"; then
      printf '[%s] COMPONENT %s: ROLLED BACK to %s after %s failed at %s\n' "$(date -Is)" "$comp" "$before_sha" "${failed[*]}" "$after_sha"
    else
      printf '[%s] COMPONENT %s: FAILED at %s (%s) and the rollback to %s did not come up cleanly\n' "$(date -Is)" "$comp" "$after_sha" "${failed[*]}" "$before_sha"
    fi
    return 1
  fi

  if ! _verify_served_commits "$after_sha" "${rebuilt[*]:-}" ""; then
    printf '[%s] COMPONENT %s: FAILED units active but a rebuilt unit does not serve %s (see DIFFERS above)\n' "$(date -Is)" "$comp" "$after_sha"
    return 1
  fi
  if [[ "$sync_ok" -eq 0 || "$unit_sync_ok" -eq 0 ]]; then
    printf '[%s] COMPONENT %s: FAILED units active at %s but a sync step needs attention (see lines above)\n' "$(date -Is)" "$comp" "$after_sha"
    return 1
  fi
  printf '[%s] COMPONENT %s: DEPLOYED at %s, %s unit(s) active\n' "$(date -Is)" "$comp" "$after_sha" "${#units[@]}"
}

_deploy_with_status() {
  local rc=0
  _deploy_status running "starting"
  caseforge_job_run_deploy || rc=$?
  _STATUS_COMMIT="$(git -C "$_STATUS_ROOT" rev-parse HEAD 2>/dev/null || true)"
  if [[ "$rc" -eq 0 ]]; then
    _deploy_status done "ok"
    rm -f "$_STATUS_ROOT/telemetry/auto-deploy.failed-sha"
  else
    _deploy_status failed "${_DEPLOY_WHY:-see telemetry/production-deploy.log}"
    if [[ -n "$_DEPLOY_TARGET" ]]; then
      printf '%s' "$_DEPLOY_TARGET" >"$_STATUS_ROOT/telemetry/auto-deploy.failed-sha"
    else
      rm -f "$_STATUS_ROOT/telemetry/auto-deploy.failed-sha"
    fi
  fi
  return "$rc"
}

if [[ -n "$_DEPLOY_COMPONENT" ]]; then
  caseforge_job_run "deploy component $_DEPLOY_COMPONENT" _run_component_deploy
else
  _rc=0
  caseforge_job_run "production deploy" _deploy_with_status || _rc=$?
  _status_file="$_STATUS_ROOT/telemetry/deploy-status.json"
  _stage="$(sed -n 's/.*"stage":"\([^"]*\)".*/\1/p' "$_status_file" 2>/dev/null || true)"
  _started="$(sed -n 's/.*"started":"\([^"]*\)".*/\1/p' "$_status_file" 2>/dev/null || true)"
  if [[ "$_rc" -ne 0 ]]; then
    printf 'deploy: incomplete: %s\n' "$(sed -n 's/.*"detail":"\([^"]*\)".*/\1/p' "$_status_file" 2>/dev/null)" >&2
    exit "$_rc"
  fi
  if [[ "$_DEPLOY_AUTO" -eq 0 && ! ( "$_stage" == "done" && "$_started" == "$_STATUS_STARTED" ) ]]; then
    echo "deploy: incomplete: another deploy holds the lock, so this run did nothing (see the deploy log)" >&2
    exit 1
  fi
fi
