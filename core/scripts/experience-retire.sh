#!/usr/bin/env bash
# DAEMON-ONLY. No Python CLI fallback. See:
#   .claude/rules/no-python-cli-fallback.md
# experience-retire — daemon-aware wrapper. Takes ONE live experience record out
# of retrieval service WITHOUT validating it ( outcome 3).
#
# Why it exists: experience-update-field(s).sh validate the WHOLE record, so a
# record that lacks a required field (the session-end hook's legacy records had
# no category, no content_path and no created) is refused for the field still
# missing and could never be demoted or retired (guard-2400, rb-6718). This sets
# `archived`, `archived_date` and `retired_reason` on the record and touches
# nothing else: retrieval skips it at once and the next archive sweep moves it
# to experience-archive.jsonl. Idempotent: a record already archived answers
# `already_archived` and is left as it was. An unknown id exits 1.
#
# Usage: bash core/scripts/experience-retire.sh <rec_id> '<reason>'
#        bash core/scripts/experience-retire.sh <rec_id> --value-file <path>
set -euo pipefail

_RUNTIME_SELF="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$_RUNTIME_SELF/../.." && pwd)"
CORE_ROOT="$PROJECT_ROOT/core"

# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_argv_strict.sh"

argv_strict_parse "experience-retire.sh" 2 "$@"
REC_ID="${ARGV_POS[0]:-}"
REASON="$(argv_strict_resolve_value "experience-retire.sh" "${ARGV_POS[1]:-}")"

if [ -z "$REC_ID" ] || [ -z "$REASON" ]; then
    argv_strict_usage "experience-retire.sh" 2
    exit 1
fi

# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_runtime.sh"

_print_result() {
    # shellcheck disable=SC2086
    printf '%s' "$1" | $(rt_python_launcher) -c "
import json, sys
print(json.dumps(json.load(sys.stdin), indent=2, ensure_ascii=False))
"
}

QUERY="id=$(rt_url_encode "$REC_ID")&reason=$(rt_url_encode "$REASON")"

rc=0
RESPONSE="$(rt_call POST /v1/experience/retire --query "$QUERY")" || rc=$?

case $rc in
    0) _print_result "$RESPONSE"; exit 0;;
    2) exit 1;;
    3)
        if rt_try_autospawn; then
            rc=0
            RESPONSE="$(rt_call POST /v1/experience/retire --query "$QUERY")" || rc=$?
            if [ "$rc" = "0" ]; then _print_result "$RESPONSE"; exit 0; fi
        fi
        rt_no_daemon_error "experience-retire.sh";;
    *) exit $rc;;
esac
