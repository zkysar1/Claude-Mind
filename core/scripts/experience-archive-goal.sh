#!/usr/bin/env bash
# DAEMON-ONLY as of 2026-05-29. No Python CLI fallback. See:
#   .claude/rules/no-python-cli-fallback.md
#   world/knowledge/tree/system/daemon-only-architecture.md
# Phase 4.25 bash-enforced goal-execution experience archive wrapper.
# Daemon path: rt_call POST /v1/experience/archive-goal.
#
# CLI args (--goal, --skill-slug, --category, --summary, --trace-file)
# plus optional stdin JSON are merged into a single JSON body.
# On success, prints the record JSON (indent=2, ensure_ascii=False) to
# stdout — byte-compat with the old CLI (experience.py archive-goal).
# --set-wm-ref instead sets WM active_context.experience_refs to the id the
# store returned (the endpoint uniquifies a colliding id) and prints one line;
# rc 4 = stored but slot not set (see _experience_wm_ref.sh).
#
# Usage: [echo '{"tree_nodes_related":["x"]}' |] bash core/scripts/experience-archive-goal.sh \
#          --goal  --skill-slug <run-scoped-slug> \
#          --category npc --summary "One-line summary" \
#          --trace-file agents/alpha/experience/trace.md
# The record id is exp-<goal>-<slug> and the script MOVES the trace file into experience/<id>.md
# (the source is unlinked), so a wrong slug consumes the trace. For a recurring goal never copy an
# example slug: use a run-scoped, content-bearing one such as groom-firing-43 (guard-3271, guard-5686).
set -euo pipefail

# --- Skinny PROJECT_ROOT resolve ------------------------------------------
_RUNTIME_SELF="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$_RUNTIME_SELF/../.." && pwd)"
CORE_ROOT="$PROJECT_ROOT/core"

# --- Parse CLI args -------------------------------------------------------
GOAL=""; SKILL_SLUG=""; CATEGORY=""; SUMMARY=""; TRACE_FILE=""; SET_WM_REF=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --goal)       GOAL="${2-}";       shift $(( $# >= 2 ? 2 : 1 ));;
        --skill-slug) SKILL_SLUG="${2-}"; shift $(( $# >= 2 ? 2 : 1 ));;
        --category)   CATEGORY="${2-}";   shift $(( $# >= 2 ? 2 : 1 ));;
        --summary)    SUMMARY="${2-}";    shift $(( $# >= 2 ? 2 : 1 ));;
        --trace-file) TRACE_FILE="${2-}"; shift $(( $# >= 2 ? 2 : 1 ));;
        --set-wm-ref) SET_WM_REF=1; shift;;
        *) shift;;
    esac
done

# --- Read optional stdin JSON BEFORE sourcing _runtime.sh -----------------
# guard-664: bound the OPTIONAL stdin read with a timeout. `[ ! -t 0 ]` only
# proves stdin is non-tty, NOT that it will reach EOF: an inherited pipe with
# no writer-close blocks a bare `cat` forever — this wrapper hung >90s
# () and timed out rc=124 () on exactly that. `timeout`
# bounds the blocking cat (verified on Git-bash), degrading a non-EOF stdin to
# an empty string (enrichment skipped) instead of hanging. The warning keeps
# the degradation visible rather than silent (rb-1189). EXPERIENCE_STDIN_TIMEOUT_S
# mirrors experience.py _read_optional_stdin (single knob, default 10s).
STDIN_JSON=""
if [ ! -t 0 ]; then
    _stdin_to="${EXPERIENCE_STDIN_TIMEOUT_S:-10}"
    _rc=0
    STDIN_JSON="$(timeout "$_stdin_to" cat)" || _rc=$?
    if [ "$_rc" != 0 ]; then
        STDIN_JSON=""
        [ "$_rc" = 124 ] && echo "[experience-archive-goal] WARN: optional stdin read timed out after ${_stdin_to}s — proceeding without enrichment (guard-664)" >&2
    fi
fi

# --- Daemon path ----------------------------------------------------------
# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_runtime.sh"
# shellcheck disable=SC1091
[ "$SET_WM_REF" = "1" ] && source "$CORE_ROOT/scripts/_experience_wm_ref.sh"

# Build JSON body: merge CLI args + optional stdin extra fields.
BODY="$($(rt_python_launcher) -c "
import json, sys
body = {}
stdin_json = sys.argv[1]
if stdin_json.strip():
    try:
        body = json.loads(stdin_json)
    except json.JSONDecodeError:
        pass
body['goal'] = sys.argv[2]
body['skill_slug'] = sys.argv[3]
body['category'] = sys.argv[4]
body['summary'] = sys.argv[5]
body['trace_file'] = sys.argv[6]
print(json.dumps(body, ensure_ascii=True))
" "$STDIN_JSON" "$GOAL" "$SKILL_SLUG" "$CATEGORY" "$SUMMARY" "$TRACE_FILE")"

_print_record() {
    # shellcheck disable=SC2086
    printf '%s' "$1" | $(rt_python_launcher) -c "
import json, sys
resp = json.load(sys.stdin)
rec = resp.get('record') or resp
print(json.dumps(rec, indent=2, ensure_ascii=False))
"
}

_landed() {
    [ "$SET_WM_REF" = "1" ] && exp_wm_ref_finish "experience-archive-goal" "$1"
    _print_record "$1"; exit 0
}

rc=0
RESPONSE="$(rt_call POST /v1/experience/archive-goal \
    --body-string "$BODY")" || rc=$?

case $rc in
    0) _landed "$RESPONSE";;
    2) exit 1;;
    3)
        # DAEMON-ONLY (2026-05-29 cutover): no Python CLI fallback.
        if rt_try_autospawn; then
            rc=0
            RESPONSE="$(rt_call POST /v1/experience/archive-goal \
                --body-string "$BODY")" || rc=$?
            if [ "$rc" = "0" ]; then _landed "$RESPONSE"; fi
        fi
        rt_no_daemon_error "experience-archive-goal.sh";;
    *) exit $rc;;
esac
