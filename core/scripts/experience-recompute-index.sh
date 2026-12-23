#!/usr/bin/env bash
# DAEMON-ONLY as of 2026-05-29. No Python CLI fallback. See:
#   .claude/rules/no-python-cli-fallback.md
#   world/knowledge/tree/system/daemon-only-architecture.md
# Recompute experiential-index.yaml from pipeline data — daemon-aware wrapper.
# Daemon path: rt_call POST /v1/experience/recompute-index.
# The endpoint returns {"ok":true,"index":{...}} — the _print_index translator
# extracts the index object and prints it with indent=2 to match the CLI output.
# Usage: bash core/scripts/experience-recompute-index.sh [--summary]
# --summary runs the same rebuild and prints ONE line instead of the index: the
# counts on success, else a failure line naming the exit code, never a line of
# zeros for a response it could not read. Exit codes are the same either way.
set -euo pipefail

# --- Skinny PROJECT_ROOT resolve ------------------------------------------
_RUNTIME_SELF="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$_RUNTIME_SELF/../.." && pwd)"
CORE_ROOT="$PROJECT_ROOT/core"

# Strict argv, before _runtime.sh: any other argument exits 2 and rebuilds nothing.
# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_argv_strict.sh"
_ACCEPTED_FLAGS="--summary"
SUMMARY=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --summary) SUMMARY=1; shift;;
        -*) argv_strict_refuse_unknown "$(basename "$0")" "$1" "$_ACCEPTED_FLAGS";;
        *) argv_strict_refuse_extra_positional "$(basename "$0")" "$1" 0 "$_ACCEPTED_FLAGS";;
    esac
done

# --- Daemon path ----------------------------------------------------------
# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_runtime.sh"

_print_index() {
    # shellcheck disable=SC2086
    printf '%s' "$1" | $(rt_python_launcher) -c "
import json, sys
resp = json.load(sys.stdin)
idx = resp.get('index') or resp
print(json.dumps(idx, indent=2, ensure_ascii=False))
"
}

# --summary on a 200 reply. Exits as _print_index would: 1 when the body is not a
# JSON object (json.load or .get raises there), else 0, also when the index is
# missing or unreadable, which prints the no-index line instead of counts.
_print_summary() {
    # shellcheck disable=SC2086
    printf '%s' "$1" | $(rt_python_launcher) -c "
import json, sys
raw = sys.stdin.read()
def fail(code):
    print('experience-recompute-index: no readable index in the response (exit %d): %s'
          % (code, ' '.join(raw[:200].split())))
    sys.exit(code)
try:
    resp = json.loads(raw)
except ValueError:
    fail(1)
if not isinstance(resp, dict):
    fail(1)
idx = resp.get('index')
idx = idx if isinstance(idx, dict) else {}
summ = idx.get('summary')
summ = summ if isinstance(summ, dict) else {}
total, acc = summ.get('total_resolved'), summ.get('accuracy_pct')
secs = [idx.get(k) for k in ('by_category', 'by_violation_cause', 'by_context_quality')]
if (type(total) is not int or type(acc) not in (int, float)
        or not all(isinstance(x, dict) for x in secs)
        or not isinstance(idx.get('last_updated'), str)):
    fail(0)
note = '' if total else '; zero resolved: a missing pipeline reads the same'
print('experiential index rebuilt: total_resolved %d (accuracy %s%%%s), by_category %d, '
      'by_violation_cause %d, by_context_quality %d, last_updated %s'
      % (total, acc, note, len(secs[0]), len(secs[1]), len(secs[2]), idx['last_updated']))
"
}

_print_reply() {
    if [ "$SUMMARY" = "1" ]; then _print_summary "$1"; else _print_index "$1"; fi
}

# --summary on a failed call: one line with the rt_call rc and the exit code, then
# the same exit as without the flag (the daemon's own error stays on stderr).
_summary_fail() {
    if [ "$SUMMARY" = "1" ]; then
        echo "experience-recompute-index: recompute failed: rt_call rc $1 (exit $2)"
    fi
}

rc=0
RESPONSE="$(rt_call POST /v1/experience/recompute-index)" || rc=$?

case $rc in
    0) _print_reply "$RESPONSE"; exit 0;;
    2) _summary_fail 2 1; exit 1;;
    3)
        # DAEMON-ONLY (2026-05-29 cutover): no Python CLI fallback.
        if rt_try_autospawn; then
            rc=0
            RESPONSE="$(rt_call POST /v1/experience/recompute-index)" || rc=$?
            if [ "$rc" = "0" ]; then _print_reply "$RESPONSE"; exit 0; fi
        fi
        _summary_fail "$rc" 1
        rt_no_daemon_error "experience-recompute-index.sh";;
    *) _summary_fail "$rc" "$rc"; exit $rc;;
esac
