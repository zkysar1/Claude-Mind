#!/usr/bin/env bash
# DAEMON-ONLY as of 2026-05-15 (H2 Wave 2). No Python CLI fallback. See:
#   .claude/rules/no-python-cli-fallback.md
#   world/knowledge/tree/system/daemon-only-architecture.md
#   zeta/reports/phase3-h2-wave-plan.md (generic store endpoint)
# reasoning-bank-increment — daemon-aware wrapper. Atomic counter
# increment + utilization_score recompute on a reasoning-bank record.
#
# Usage:  reasoning-bank-increment.sh <id> <field>
#   e.g.  reasoning-bank-increment.sh rb-001 utilization.times_helpful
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
FIELD=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        -h|--help) argv_strict_help "reasoning-bank-increment.sh" "<id> <field>" "-h|--help (this wrapper takes no other flags)";;
        -*) argv_strict_refuse_unknown "reasoning-bank-increment.sh" "$1" "-h|--help (this wrapper takes no other flags)";;
        *)
            if [ -z "$REC_ID" ]; then REC_ID="$1"
            elif [ -z "$FIELD" ]; then FIELD="$1"
            else argv_strict_refuse_extra_positional "reasoning-bank-increment.sh" "$1" 2 "-h|--help"
            fi
            shift;;
    esac
done

if [ -z "$REC_ID" ] || [ -z "$FIELD" ]; then
    echo "Usage: reasoning-bank-increment.sh <id> <field>" >&2
    exit 1
fi

# : REFUSE A CROSS-STORE ID BEFORE IT SPOOLS. Mirror of the check in
# guardrails-increment.sh — read the rationale there. This is the side the
# damage actually landed on: 7 of the 8 measured misrouted rows are guard-* ids
# spooled through THIS wrapper into reasoning-bank-utilization.jsonl, where
# utilization_of() for those guardrails never reads them (measured 2026-09-17,
# echo). Every one of 10,634 rb ids starts with `rb-`, so no ordinary
# increment is refused — but ONE legitimate call is, and it lands on THIS side:
# utilization-correct.sh zeroing an already-misrouted guard-* row routes here by
# STORE and is refused. Read the scoped note in the sibling wrapper before
# acting on that; the credit-restoration path is open, only the cleanup is not.
case "$REC_ID" in
    rb-*) ;;
    *)  printf '{"error": "wrong_store_id", "detail": "reasoning-bank-increment.sh takes an rb-* id, got: %s — a cross-store id spools to the wrong sidecar and its credit becomes unreadable (g-115-6903)."}\n' "$REC_ID" >&2
        exit 1;;
esac

# --- Daemon path ----------------------------------------------------------
# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_runtime.sh"

_print_record() {
    # shellcheck disable=SC2086
    printf '%s' "$1" | $(rt_python_launcher) -c "
import json, sys
resp = json.load(sys.stdin)
rec = resp.get('record') or resp
# : SURFACE THE SPOOL LANE. On a spooled increment () the
# daemon returns {'ok':true,'spooled':true,'record':{'id':...}} and that record
# is a bare id BY DESIGN — the spool path deliberately does not read the content
# store. Printing only the record made a working write indistinguishable from a
# no-op: the caller sees {'id':'rb-2648'}, re-reads the CONTENT store, finds the
# embedded utilization block unchanged (frozen by design post-cutover) and
# concludes the counter was lost. It was not; it lands in the sidecar at flush.
# Two agents reached that wrong conclusion before this line existed.
if resp.get('spooled'):
    rec = dict(rec)
    rec['spooled'] = True
    rec['where'] = ('appended to this box local spool; lands in the '
                    '<kind>-utilization.jsonl SIDECAR at flush, NOT in the '
                    'content record. Read counters via utilization_of(), never '
                    'from the record embedded utilization block.')
print(json.dumps(rec, indent=2, ensure_ascii=False))
"
}

QUERY="store=reasoning-bank&id=$(rt_url_encode "$REC_ID")&field=$(rt_url_encode "$FIELD")"

rc=0
RESPONSE="$(rt_call POST /v1/store/increment \
    --query "$QUERY")" || rc=$?

case $rc in
    0) _print_record "$RESPONSE"; exit 0;;
    2) exit 1;;
    3)
        # DAEMON-ONLY (2026-05-15 cutover): no Python CLI fallback.
        if rt_try_autospawn; then
            rc=0
            RESPONSE="$(rt_call POST /v1/store/increment \
                --query "$QUERY")" || rc=$?
            if [ "$rc" = "0" ]; then _print_record "$RESPONSE"; exit 0; fi
        fi
        rt_no_daemon_error "reasoning-bank-increment.sh";;
    *) exit $rc;;
esac
