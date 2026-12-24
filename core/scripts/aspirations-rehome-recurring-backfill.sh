#!/usr/bin/env bash
# aspirations-rehome-recurring-backfill.sh — one-shot sweep over ALREADY-ARCHIVED
# aspirations for stranded live recurring goals (, 2026-09-01).
#
# The archive-time guard (complete / complete-intent / retire) now re-homes a
# live recurring goal into a live container instead of archiving it, because
# an archived recurring goal is undetectably dead: the selector never reads the
# archive and every cadence instrument is scoped away from it. This wrapper
# applies the same rule to aspirations archived BEFORE the guard existed.
#
# Usage: bash core/scripts/aspirations-rehome-recurring-backfill.sh
#            [--source world|agent] [--target <live-asp-id>] [--dry-run]
#   --target   the live aspiration that adopts the goals; without it the daemon
#              auto-detects (recurring.rehome_container in core/config/
#              aspirations.yaml, else the live aspiration flagged
#              `recurring_home: true`, else the live ACTIVE aspiration holding
#              the most recurring goals). No live container => rc=1 with
#              recurring_rehome_target_missing, nothing written.
#   --dry-run  report the plan (moved ids per archived aspiration), write nothing.
# Output: one JSON object (archived_scanned, stranded_aspirations, moved,
# moved_count, target, target_how); warnings on stderr. Idempotent.
# Daemon-only (no Python CLI fallback): POST /v1/aspirations/rehome-recurring-backfill.
set -euo pipefail
_RUNTIME_SELF="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$_RUNTIME_SELF/../.." && pwd)"
CORE_ROOT="$PROJECT_ROOT/core"

# --- Parse args -----------------------------------------------------------
source "$CORE_ROOT/scripts/_argv_strict.sh"

# ONE literal, shared by the help text and the refusal message — never two
# copies (see argv_strict_refuse_unknown's header in _argv_strict.sh).
_ACCEPTED_FLAGS="--source <world|agent> | --target <live-asp-id> | --dry-run | -h | --help"

# A flag whose value is missing would eat the next flag: `--target --dry-run`
# moved the goals for real. Refused, like a flag this script doesn't know. An
# empty value is refused as well: the daemon then chose the target by itself.
_value() {
    argv_strict_refuse_flaglike_value "$(basename "$0")" "$1" "$2" "$_ACCEPTED_FLAGS"
    if [ -z "$2" ]; then
        printf '%s: %s needs a value — refusing.\n  Accepted flags: %s\n' \
            "$(basename "$0")" "$1" "$_ACCEPTED_FLAGS" >&2
        exit 2
    fi
}

SOURCE_VAL="world"
TARGET_VAL=""
DRY_RUN="false"
while [[ $# -gt 0 ]]; do
    case "$1" in
        --source)  _value "$1" "${2-}"; SOURCE_VAL="${2-}"; shift $(( $# >= 2 ? 2 : 1 ));;
        --target)  _value "$1" "${2-}"; TARGET_VAL="${2-}"; shift $(( $# >= 2 ? 2 : 1 ));;
        --dry-run) DRY_RUN="true"; shift;;
        -h|--help) sed -n '2,22p' "$0"; exit 0;;
        -*)
            argv_strict_refuse_unknown "$(basename "$0")" "$1" "$_ACCEPTED_FLAGS";;
        *)
            argv_strict_refuse_extra_positional "$(basename "$0")" "$1" 0 "$_ACCEPTED_FLAGS";;
    esac
done

source "$CORE_ROOT/scripts/_runtime.sh"

QUERY="source=${SOURCE_VAL}&dry_run=${DRY_RUN}"
[[ -n "$TARGET_VAL" ]] && QUERY="${QUERY}&rehome_target=${TARGET_VAL}"

_print_response() {
    printf '%s' "$1" | $(rt_python_launcher) -c "
import json, sys
resp = json.load(sys.stdin)
for w in resp.get('warnings') or []:
    print('WARNING: ' + w, file=sys.stderr)
resp.pop('warnings', None)
print(json.dumps(resp, ensure_ascii=False))
"
}

rc=0
RESPONSE="$(rt_call POST /v1/aspirations/rehome-recurring-backfill \
    --query "$QUERY")" || rc=$?
case $rc in
    0)
        _print_response "$RESPONSE"
        exit 0;;
    2)
        exit 1;;
    3)
        if rt_try_autospawn; then
            rc=0
            RESPONSE="$(rt_call POST /v1/aspirations/rehome-recurring-backfill \
                --query "$QUERY")" || rc=$?
            if [ "$rc" = "0" ]; then
                _print_response "$RESPONSE"
                exit 0
            fi
        fi
        rt_no_daemon_error "aspirations-rehome-recurring-backfill.sh";;
    *)
        exit $rc;;
esac
