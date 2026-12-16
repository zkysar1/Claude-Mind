#!/usr/bin/env bash
# DAEMON-ONLY as of 2026-05-29. No Python CLI fallback. See:
#   .claude/rules/no-python-cli-fallback.md
#   world/knowledge/tree/system/daemon-only-architecture.md
# pattern-signatures-record-outcome — daemon-aware wrapper. Records a
# pattern match outcome (CONFIRMED or CORRECTED) for a signature record.
#
# Hot path:
#   1. Skinny PROJECT_ROOT resolve (no _paths.sh)
#   2. Parse positional args (rec_id, outcome)
#   3. POST /v1/pattern-signatures/record-outcome?rec_id=<id>&outcome=<outcome>
#   4. On 200, print the record to stdout (indent=2, ensure_ascii=False)
#
# Usage: bash core/scripts/pattern-signatures-record-outcome.sh <rec_id> <outcome> [--expect-key <content key>]
#   rec_id:  Pattern signature ID (e.g. sig-001)
#   outcome: CONFIRMED or CORRECTED
#
# --expect-key (): refuse the outcome unless the record this id holds has that
# content key, the one the add printed. An id names a record only until the next cross-box
# merge, and an outcome by the old id used to credit the OTHER record.
set -euo pipefail

# --- Skinny PROJECT_ROOT resolve ------------------------------------------
_RUNTIME_SELF="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$_RUNTIME_SELF/../.." && pwd)"
CORE_ROOT="$PROJECT_ROOT/core"

# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_argv_strict.sh"

# --- Parse args -----------------------------------------------------------
# --expect-key <content key> (): see the usage note at the top of this file.
REC_ID=""
OUTCOME=""
ARGV_EXPECT_KEY=""
_FORM="<rec_id> <outcome> [--expect-key <content key>]"
_ACCEPTED_FLAGS="-h|--help, --expect-key <content key> (this wrapper takes no other flags)"
while [[ $# -gt 0 ]]; do
    case "$1" in
        -h|--help) argv_strict_help "pattern-signatures-record-outcome.sh" "$_FORM" "$_ACCEPTED_FLAGS";;
        --expect-key|--expect-key=*)
            argv_strict_take_expect_key "pattern-signatures-record-outcome.sh" 2 "Usage: pattern-signatures-record-outcome.sh $_FORM" "$@"
            shift "$ARGV_SHIFT";;
        -*) argv_strict_refuse_unknown "pattern-signatures-record-outcome.sh" "$1" "$_ACCEPTED_FLAGS";;
        *)
            if [ -z "$REC_ID" ]; then REC_ID="$1"
            elif [ -z "$OUTCOME" ]; then OUTCOME="$1"
            else argv_strict_refuse_extra_positional "pattern-signatures-record-outcome.sh" "$1" 2 "$_ACCEPTED_FLAGS"
            fi
            shift;;
    esac
done

if [ -z "$REC_ID" ]; then
    echo "Error: rec_id is required (positional arg 1)" >&2
    exit 1
fi
if [ -z "$OUTCOME" ]; then
    echo "Error: outcome is required (positional arg 2: CONFIRMED or CORRECTED)" >&2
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
    # A key was sent: require the proof that the daemon compared it (exit 5 when it did not).
    argv_strict_expect_echo_check "pattern-signatures-record-outcome.sh" "$1"
}

QUERY="rec_id=$(rt_url_encode "$REC_ID")&outcome=$(rt_url_encode "$OUTCOME")"
if [ -n "$ARGV_EXPECT_KEY" ]; then
    QUERY="$QUERY&expect_key=$(rt_url_encode "$ARGV_EXPECT_KEY")"
fi

rc=0
RESPONSE="$(rt_call POST /v1/pattern-signatures/record-outcome \
    --query "$QUERY")" || rc=$?

case $rc in
    0) _print_record "$RESPONSE"; exit 0;;
    2) exit 1;;
    3)
        # DAEMON-ONLY (2026-05-29 cutover): no Python CLI fallback.
        if rt_try_autospawn; then
            rc=0
            RESPONSE="$(rt_call POST /v1/pattern-signatures/record-outcome \
                --query "$QUERY")" || rc=$?
            if [ "$rc" = "0" ]; then _print_record "$RESPONSE"; exit 0; fi
        fi
        rt_no_daemon_error "pattern-signatures-record-outcome.sh";;
    *) exit $rc;;
esac
