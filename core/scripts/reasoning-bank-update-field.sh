#!/usr/bin/env bash
# DAEMON-ONLY as of 2026-05-15 (H2 Wave 2). No Python CLI fallback. See:
#   .claude/rules/no-python-cli-fallback.md
#   world/knowledge/tree/system/daemon-only-architecture.md
#   zeta/reports/phase3-h2-wave-plan.md (generic store endpoint)
# reasoning-bank-update-field — daemon-aware wrapper. Updates a single
# field on a reasoning-bank record.
#
# Usage:  reasoning-bank-update-field.sh <id> <field> <value>
#
set -euo pipefail

# --- Skinny PROJECT_ROOT resolve ------------------------------------------
_RUNTIME_SELF="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$_RUNTIME_SELF/../.." && pwd)"
CORE_ROOT="$PROJECT_ROOT/core"

# --- Mind-store write guard ( OUTCOME 3) -----------------------
# Researcher (and unmarked-default-researcher) subagent contexts are refused
# before any store write; fail-open on identification error AND on an absent
# guard script (a sandbox copy or a half-promoted tree, ). Role rule:
# core/config/conventions/agent-spawning.md. One shared module (guard-2676).
if [ -f "$CORE_ROOT/scripts/subagent-write-guard.sh" ] \
   && ! bash "$CORE_ROOT/scripts/subagent-write-guard.sh" "$0"; then exit 3; fi

# --- Parse args -----------------------------------------------------------
# STRICT argv (). The previous `-*) shift;;` arm SWALLOWED unknown
# flags, sliding the next argument into <value> and clobbering the record with
# rc=0. Refusals exit 2 SPECIFICALLY — see core/scripts/_argv_strict.sh.
# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_argv_strict.sh"

# --expect-key <content key> (): refuse the write unless the record this id holds has
# that key, the one the add printed. An id names a record only until the next cross-box merge.
ARGV_ALLOW_EXPECT_KEY=1
argv_strict_parse "reasoning-bank-update-field.sh" 3 "$@"
REC_ID="${ARGV_POS[0]:-}"
FIELD="${ARGV_POS[1]:-}"
VALUE="$(argv_strict_resolve_value "reasoning-bank-update-field.sh" "${ARGV_POS[2]:-}")"

if [ -z "$REC_ID" ] || [ -z "$FIELD" ] || [ -z "$VALUE" ]; then
    argv_strict_usage "reasoning-bank-update-field.sh" 3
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
    argv_strict_expect_echo_check "reasoning-bank-update-field.sh" "$1"
}

# The value rides the request body (): in the query it dies HTTP 414 once the
# request line passes the HTTP server's 65536 bytes.
QUERY="store=reasoning-bank&id=$(rt_url_encode "$REC_ID")&field=$(rt_url_encode "$FIELD")"
if [ -n "$ARGV_EXPECT_KEY" ]; then
    QUERY="$QUERY&expect_key=$(rt_url_encode "$ARGV_EXPECT_KEY")"
fi

rc=0
RESPONSE="$(rt_call POST /v1/store/set-field \
    --query "$QUERY" \
    --body-string "$VALUE")" || rc=$?

case $rc in
    0) _print_record "$RESPONSE"; exit 0;;
    2) exit 1;;
    3)
        # DAEMON-ONLY (2026-05-15 cutover): no Python CLI fallback.
        if rt_try_autospawn; then
            rc=0
            RESPONSE="$(rt_call POST /v1/store/set-field \
                --query "$QUERY" \
                --body-string "$VALUE")" || rc=$?
            if [ "$rc" = "0" ]; then _print_record "$RESPONSE"; exit 0; fi
        fi
        rt_no_daemon_error "reasoning-bank-update-field.sh";;
    *) exit $rc;;
esac
