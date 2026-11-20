#!/usr/bin/env bash
# DAEMON-ONLY as of 2026-05-15 (H2 Wave 3). No Python CLI fallback. See:
#   .claude/rules/no-python-cli-fallback.md
#   world/knowledge/tree/system/daemon-only-architecture.md
#   zeta/reports/phase3-h2-wave-plan.md (generic store endpoint)
# pattern-signatures-set-status -- daemon-aware wrapper. Updates the status
# field on a pattern-signature record (set-field specialization).
#
# Usage:  pattern-signatures-set-status.sh <id> <status>
#
set -euo pipefail

# --- Skinny PROJECT_ROOT resolve ------------------------------------------
_RUNTIME_SELF="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$_RUNTIME_SELF/../.." && pwd)"
CORE_ROOT="$PROJECT_ROOT/core"

# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_argv_strict.sh"

# --- Parse args -----------------------------------------------------------
REC_ID=""
STATUS=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        -h|--help) argv_strict_help "pattern-signatures-set-status.sh" "<id> <status>" "-h|--help (this wrapper takes no other flags)";;
        -*) argv_strict_refuse_unknown "pattern-signatures-set-status.sh" "$1" "-h|--help (this wrapper takes no other flags)";;
        *)
            if [ -z "$REC_ID" ]; then REC_ID="$1"
            elif [ -z "$STATUS" ]; then STATUS="$1"
            else argv_strict_refuse_extra_positional "pattern-signatures-set-status.sh" "$1" 2 "-h|--help"
            fi
            shift;;
    esac
done

if [ -z "$REC_ID" ] || [ -z "$STATUS" ]; then
    echo "Usage: pattern-signatures-set-status.sh <id> <status>" >&2
    exit 1
fi

# --- Daemon path ----------------------------------------------------------
# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_runtime.sh"

_print_record() {
    # shellcheck disable=SC2086
    printf '%s' "$1" | $(rt_python_launcher) -c "
import json, sys
resp = json.load(sys.stdin)
rec = resp.get('record') or resp
print(json.dumps(rec, indent=2, ensure_ascii=False))
"
}

QUERY="store=pattern-signatures&id=$(rt_url_encode "$REC_ID")&field=status&value=$(rt_url_encode "$STATUS")"

rc=0
RESPONSE="$(rt_call POST /v1/store/set-field \
    --query "$QUERY")" || rc=$?

case $rc in
    0) _print_record "$RESPONSE"; exit 0;;
    2) exit 1;;
    3)
        # DAEMON-ONLY (2026-05-15 cutover): no Python CLI fallback.
        if rt_try_autospawn; then
            rc=0
            RESPONSE="$(rt_call POST /v1/store/set-field \
                --query "$QUERY")" || rc=$?
            if [ "$rc" = "0" ]; then _print_record "$RESPONSE"; exit 0; fi
        fi
        rt_no_daemon_error "pattern-signatures-set-status.sh";;
    *) exit $rc;;
esac
