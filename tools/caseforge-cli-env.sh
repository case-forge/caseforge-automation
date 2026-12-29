#!/usr/bin/env bash

export CASEFORGE_OPS_DB="${CASEFORGE_OPS_DB:-ops/caseforge-ops-dev-scratch.sqlite3}"

_caseforge_cli_run() {
    local runtime_label="$1"
    local model_label="$2"
    local command_name="$3"
    shift 3

    CASEFORGE_RUNTIME_LABEL="${CASEFORGE_RUNTIME_LABEL:-$runtime_label}" \
    CASEFORGE_MODEL_LABEL="${CASEFORGE_MODEL_LABEL:-$model_label}" \
    CASEFORGE_ACTOR_KIND="${CASEFORGE_ACTOR_KIND:-agent}" \
    command "$command_name" "$@"
}

codex() {
    _caseforge_cli_run "codex-cli" "Codex" "codex" "$@"
}

claude() {
    _caseforge_cli_run "claude-cli" "Claude Code" "claude" "$@"
}
