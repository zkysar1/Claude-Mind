#!/usr/bin/env bash
# DAEMON-ONLY. No Python CLI fallback. See:
#   .claude/rules/no-python-cli-fallback.md
# experience-update-fields — daemon-aware wrapper. Sets SEVERAL flat fields on
# an experience record (live or archive) in ONE locked write, validating the
# whole record ONCE after all of them ( outcome 2).
#
# Why it exists: experience-update-field.sh validates the WHOLE record after
# setting ONE field, so a record that lacks two required fields (category AND
# content_path) is refused for the field still missing, every time; one field
# at a time can never repair it (guard-2400). This is the one-call repair.
# Same rejections as the single-field form: `created` and dotted names.
#
# Usage: bash core/scripts/experience-update-fields.sh <rec_id> '<json object>'
#        bash core/scripts/experience-update-fields.sh <rec_id> --value-file <path>
set -euo pipefail

_RUNTIME_SELF="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$_RUNTIME_SELF/../.." && pwd)"
CORE_ROOT="$PROJECT_ROOT/core"

# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_argv_strict.sh"

argv_strict_parse "experience-update-fields.sh" 2 "$@"
REC_ID="${ARGV_POS[0]:-}"
FIELDS="$(argv_strict_resolve_value "experience-update-fields.sh" "${ARGV_POS[1]:-}")"

if [ -z "$REC_ID" ] || [ -z "$FIELDS" ]; then
    argv_strict_usage "experience-update-fields.sh" 2
    exit 1
fi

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

QUERY="id=$(rt_url_encode "$REC_ID")&fields=$(rt_url_encode "$FIELDS")"

rc=0
RESPONSE="$(rt_call POST /v1/experience/update-field --query "$QUERY")" || rc=$?

case $rc in
    0) _print_record "$RESPONSE"; exit 0;;
    2) exit 1;;
    3)
        if rt_try_autospawn; then
            rc=0
            RESPONSE="$(rt_call POST /v1/experience/update-field --query "$QUERY")" || rc=$?
            if [ "$rc" = "0" ]; then _print_record "$RESPONSE"; exit 0; fi
        fi
        rt_no_daemon_error "experience-update-fields.sh";;
    *) exit $rc;;
esac
