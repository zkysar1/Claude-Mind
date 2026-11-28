#!/usr/bin/env bash
# DAEMON-ONLY as of 2026-05-15 (H2 Wave 3). No Python CLI fallback. See:
#   .claude/rules/no-python-cli-fallback.md
#   world/knowledge/tree/system/daemon-only-architecture.md
#   zeta/reports/phase3-h2-wave-plan.md (generic store endpoint)
# pattern-signatures-update -- daemon-aware wrapper. Full replace of a
# pattern-signature record from stdin JSON.
#
# Usage:  pattern-signatures-update.sh <rec_id> [--expect-key <content key>]
#
# --expect-key (): refuse the replace unless the record this id holds has that content
# key, the one the add printed. An id names a record only until the next cross-box merge, and a
# full replace by the old id used to overwrite the OTHER record.
#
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
ARGV_EXPECT_KEY=""
_FORM="<rec_id> [--expect-key <content key>]"
_ACCEPTED_FLAGS="-h|--help, --expect-key <content key> (this wrapper takes no other flags)"
while [[ $# -gt 0 ]]; do
    case "$1" in
        -h|--help) argv_strict_help "pattern-signatures-update.sh" "$_FORM" "$_ACCEPTED_FLAGS";;
        --expect-key|--expect-key=*)
            argv_strict_take_expect_key "pattern-signatures-update.sh" 1 "Usage: pattern-signatures-update.sh $_FORM" "$@"
            shift "$ARGV_SHIFT";;
        -*) argv_strict_refuse_unknown "pattern-signatures-update.sh" "$1" "$_ACCEPTED_FLAGS";;
        *)
            if [ -z "$REC_ID" ]; then REC_ID="$1"
            else argv_strict_refuse_extra_positional "pattern-signatures-update.sh" "$1" 1 "$_ACCEPTED_FLAGS"; fi
            shift;;
    esac
done

if [ -z "$REC_ID" ]; then
    echo "Usage: pattern-signatures-update.sh $_FORM" >&2
    exit 1
fi

# Read stdin (the full JSON record) BEFORE invoking the daemon.
BODY="$(cat)"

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
    argv_strict_expect_echo_check "pattern-signatures-update.sh" "$1"
}

QUERY="store=pattern-signatures&id=$(rt_url_encode "$REC_ID")"
if [ -n "$ARGV_EXPECT_KEY" ]; then
    QUERY="$QUERY&expect_key=$(rt_url_encode "$ARGV_EXPECT_KEY")"
fi

rc=0
RESPONSE="$(rt_call POST /v1/store/replace \
    --query "$QUERY" \
    --body-string "$BODY")" || rc=$?

case $rc in
    0) _print_record "$RESPONSE"; exit 0;;
    2) exit 1;;
    3)
        # DAEMON-ONLY (2026-05-15 cutover): no Python CLI fallback.
        if rt_try_autospawn; then
            rc=0
            RESPONSE="$(rt_call POST /v1/store/replace \
                --query "$QUERY" \
                --body-string "$BODY")" || rc=$?
            if [ "$rc" = "0" ]; then _print_record "$RESPONSE"; exit 0; fi
        fi
        rt_no_daemon_error "pattern-signatures-update.sh";;
    *) exit $rc;;
esac
