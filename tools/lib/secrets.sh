#!/usr/bin/env bash
caseforge_load_secrets() {
  local root="$1" exports file="${CASEFORGE_ENV_FILE:-}" traced=0
  [[ $- == *x* ]] && { traced=1; set +x; }
  if [[ -z "$file" ]]; then
    if exports="$(
      if [[ -f "$root/.secrets/azure-sp-env" ]]; then set -a; . "$root/.secrets/azure-sp-env"; set +a; fi
      python3 "$root/tools/load_kv_secrets.py" --shell --cached
    )"; then
      eval "$exports"
      exports=""
      [[ "$traced" -eq 1 ]] && set -x
      return 0
    fi
    file="$root/.secrets/caseforge-env"
    printf '[secrets] Key Vault could not be read; %s\n' "$([[ -f "$file" ]] && echo "using $file" || echo "this job has no secrets")" >&2
  fi
  if [[ -f "$file" ]]; then
    set -a
    . "$file"
    set +a
  fi
  [[ "$traced" -eq 1 ]] && set -x
  return 0
}
