#!/usr/bin/env bash
# DAEMON-ONLY as of 2026-05-29. No Python CLI fallback. See:
#   .claude/rules/no-python-cli-fallback.md
#   world/knowledge/tree/system/daemon-only-architecture.md
# Update a field in the shared team state — daemon-aware wrapper.
# Daemon path: rt_call POST /v1/team-state/update.
# Usage: bash core/scripts/team-state-update.sh --field <path> --value '<json>' [--operation set|append|remove]
#    or: printf '%s' '<json>' | bash core/scripts/team-state-update.sh --field <path> --value-stdin [--operation ...]
# --value-stdin sends the value as the request body, so no command line or URL carries it: Windows argv mangles
# an embedded quote () and a long value in the query was cut short (guard-7525).
set -euo pipefail

_RUNTIME_SELF="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$_RUNTIME_SELF/../.." && pwd)"
CORE_ROOT="$PROJECT_ROOT/core"

# Value-arg pattern: "${2-}" + safe shift; see _runtime.sh / tree-read.sh.
FIELD=""; VALUE=""; OPERATION=""; VALUE_STDIN=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --field)     FIELD="${2-}";     shift $(( $# >= 2 ? 2 : 1 ));;
        --value)     VALUE="${2-}";     shift $(( $# >= 2 ? 2 : 1 ));;
        --value-stdin) VALUE_STDIN=1;   shift;;
        --operation) OPERATION="${2-}"; shift $(( $# >= 2 ? 2 : 1 ));;
        --author)    shift $(( $# >= 2 ? 2 : 1 ));;  # daemon uses X-Mind-Agent header
        *) shift;;
    esac
done

BODY_ARGS=()
if [ "$VALUE_STDIN" = "1" ]; then
    if [ -n "$VALUE" ]; then
        echo "team-state-update.sh: pass --value or --value-stdin, not both" >&2
        exit 2
    fi
    # shellcheck disable=SC1091
    source "$CORE_ROOT/scripts/_stdin_body.sh"
    stdin_body_read "team-state-update.sh" "--field <path> --value-stdin"
    [ -z "$STDIN_BODY" ] || BODY_ARGS=(--body-string "$STDIN_BODY")
fi

# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_runtime.sh"

QUERY=""
_append_q() { [ -n "$QUERY" ] && QUERY+="&"; QUERY+="$1"; }
[ -n "$FIELD" ]     && _append_q "field=$(rt_url_encode "$FIELD")"
[ -n "$VALUE" ]     && _append_q "value=$(rt_url_encode "$VALUE")"
[ -n "$OPERATION" ] && _append_q "operation=$(rt_url_encode "$OPERATION")"

_translate() {
    # CLI printed: "Updated {field}" — extract field from daemon JSON response.
    # Application errors ({"error": ...}) must surface as exit 1, not be
    # swallowed as transport success (A7: empty-field rejection was invisible
    # to callers because this path always exited 0).
    # shellcheck disable=SC2086
    printf '%s' "$1" | $(rt_python_launcher) -c "
import json, sys
resp = json.load(sys.stdin)
if 'error' in resp:
    print(resp.get('detail') or resp['error'], file=sys.stderr)
    sys.exit(1)
print('Updated ' + resp['field'])
"
}

rc=0
RESPONSE="$(rt_call POST /v1/team-state/update --query "$QUERY" ${BODY_ARGS[@]+"${BODY_ARGS[@]}"})" || rc=$?

case $rc in
    0) _translate "$RESPONSE"; exit $?;;
    2) exit 1;;
    3)
        # DAEMON-ONLY (2026-05-29 cutover): no Python CLI fallback.
        if rt_try_autospawn; then
            rc=0
            RESPONSE="$(rt_call POST /v1/team-state/update --query "$QUERY" ${BODY_ARGS[@]+"${BODY_ARGS[@]}"})" || rc=$?
            if [ "$rc" = "0" ]; then _translate "$RESPONSE"; exit $?; fi
        fi
        rt_no_daemon_error "team-state-update.sh";;
    *) exit $rc;;
esac
