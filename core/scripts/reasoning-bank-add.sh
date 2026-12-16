#!/usr/bin/env bash
# DAEMON-ONLY as of 2026-05-15 (H2 Wave 2). No Python CLI fallback. See:
#   .claude/rules/no-python-cli-fallback.md
#   world/knowledge/tree/system/daemon-only-architecture.md
#   zeta/reports/phase3-h2-wave-plan.md (generic store endpoint)
# reasoning-bank-add — daemon-aware wrapper. Appends a reasoning-bank
# record from stdin JSON.
#
# Hot path:
#   1. Skinny PROJECT_ROOT resolve (no _paths.sh)
#   2. Read stdin body (JSON reasoning-bank record)
#   3. POST /v1/store/append?store=reasoning-bank
#   4. On 200, print the record to stdout (indent=2, ensure_ascii=False)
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
SCHEMA=0
ALLOW_NEAR_DUP=0
OVERRIDE_MINTER=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --schema) SCHEMA=1; shift;;
        --allow-near-dup) ALLOW_NEAR_DUP=1; shift;;
        --override-minter)
            # : write past the designated-minter refusal. The justification is
            # REQUIRED and is logged; a bare flag is a usage error, not an override.
            if [[ $# -lt 2 ]] || [[ -z "${2//[[:space:]]/}" ]]; then
                echo "Error: --override-minter needs a non-empty justification: --override-minter \"<why this box must mint>\"." >&2
                exit 2
            fi
            OVERRIDE_MINTER="$2"; shift 2;;
        --help|-h)
            # A stdin-body reader HANGS on --help without this branch (guard-3145).
            echo "Usage: bash $0 < record.json   — the record is JSON on STDIN; field values NEVER come from flags. --allow-near-dup bypasses the near-duplicate refusal (g-115-6948)." >&2
            echo "--override-minter \"<why>\" writes past the designated-minter refusal (this box is not the deployment's minter) and logs the justification to the override ledger (g-115-14785)." >&2
            echo "Canonical form: core/config/conventions/stdin-json-inputs.md" >&2
            exit 0;;
        *)
            # Was `*) shift;;` — silently discarded flags, then blocked forever in
            # BODY="$(cat)" wherever stdin never delivers EOF ().
            echo "Error: '$1' is not a CLI flag for this script — the record goes in the JSON body via stdin." >&2
            echo "Run: bash $0 --help" >&2
            exit 2;;
    esac
done

if [ "$SCHEMA" = "1" ]; then
    echo "Error: --schema is no longer available. See mind_api/src/endpoints/store.py + mind_api/src/store_registry.py for the reasoning-bank record contract." >&2
    exit 1
fi

# Read stdin (the JSON reasoning-bank record) BEFORE invoking the daemon. Bounded: an
# open-but-idle stdin exits 2 with a usage error instead of wedging ().
source "$CORE_ROOT/scripts/_stdin_body.sh"
stdin_body_read "reasoning-bank-add.sh"
BODY="$STDIN_BODY"

# --- Daemon path ----------------------------------------------------------
# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_runtime.sh"

# : forward the near-dup override as a transport field the daemon
# pops before validation. Injected here (not by the caller) so the flag stays
# a CLI concern and the JSON contract on stdin is unchanged.
if [ "${ALLOW_NEAR_DUP}" = "1" ]; then
    # shellcheck disable=SC2086
    BODY="$(printf '%s' "$BODY" | $(rt_python_launcher) -c "
import json, sys
d = json.load(sys.stdin)
d['allow_near_dup'] = True
print(json.dumps(d, ensure_ascii=False))
")"
fi

# : forward the designated-minter override the same way. The justification
# reaches the interpreter through its environment, never through the python source
# (guard-165), and the daemon pops the field before validation.
if [ -n "${OVERRIDE_MINTER}" ]; then
    # shellcheck disable=SC2086
    BODY="$(printf '%s' "$BODY" | OVERRIDE_MINTER_JUSTIFICATION="$OVERRIDE_MINTER" $(rt_python_launcher) -c "
import json, os, sys
d = json.load(sys.stdin)
d['override_minter'] = os.environ['OVERRIDE_MINTER_JUSTIFICATION']
print(json.dumps(d, ensure_ascii=False))
")"
fi

# --- Advisory near-duplicate warning () --------------------------
# Prints ONE stderr advisory when this record closely resembles an existing
# ACTIVE entry. ADVISORY ONLY — it MUST NOT gate the add: a false positive that
# refuses a legitimate entry is worse than the duplicate it would have prevented.
# The helper always exits 0 on its own; `|| true` is the second guard so a
# helper crash cannot trip `set -e` and fail the append. Runs BEFORE the append
# so the warning can name the EXISTING entry — the new record's id is assigned
# server-side inside the lock and is not known here.
# Empty BODY skips the gate entirely (): an empty add is already an
# error the store reports downstream, so piping nothing to an advisory gate can
# only produce noise.
if [ -n "$BODY" ]; then
    # Python gets a native path: under an inherited MSYS_NO_PATHCONV=1 the /c/... form is not
    # converted, the helper is never opened, and "|| true" hides that ().
    _scripts_dir="$CORE_ROOT/scripts"
    if command -v cygpath >/dev/null 2>&1; then _scripts_dir="$(cygpath -m "$_scripts_dir" || printf '%s' "$_scripts_dir")"; fi
    # shellcheck disable=SC2086
    printf '%s' "$BODY" | $(rt_python_launcher) "$_scripts_dir/store_dupe_warn.py" \
        --store reasoning-bank || true
    # A category label the registry does not hold: says so and how to register it; never
    # blocks (). A tree that does not carry the helper stays quiet.
    if [ -f "$_scripts_dir/category_label_advise.py" ]; then
        # shellcheck disable=SC2086
        printf '%s' "$BODY" | $(rt_python_launcher) "$_scripts_dir/category_label_advise.py" --store reasoning-bank || true
    fi
fi

_print_record() {
    # shellcheck disable=SC2086
    printf '%s' "$1" | $(rt_python_launcher) -c "
import json, sys
resp = json.load(sys.stdin)
rec = resp.get('record') or resp
# : the content key names THIS record across a re-id. It is appended to the record, so
# it sits right beside the id (the daemon allocates the id as the record's last field); the author
# cites it later as --expect-key to the update-field wrappers.
key = resp.get('content_key') if rec is not resp else None
if key:
    rec = dict(rec, content_key=key)
print(json.dumps(rec, indent=2, ensure_ascii=False))
"
}

rc=0
RESPONSE="$(rt_call POST /v1/store/append \
    --query "store=reasoning-bank" \
    --body-string "$BODY")" || rc=$?

case $rc in
    0) _print_record "$RESPONSE"; exit 0;;
    2)
        # Surface the daemon's refusal verbatim before the nonzero exit
        # (guard-1673: never discard the consumer's precise reason; guard-1720:
        # a rejected write must not read as success). A 409 near_duplicate
        # () carries the strengthen-instead pointer the writer needs.
        if [ -n "${RESPONSE:-}" ]; then printf '%s\n' "$RESPONSE" >&2; fi
        exit 1;;
    3)
        # DAEMON-ONLY (2026-05-15 cutover): no Python CLI fallback.
        if rt_try_autospawn; then
            rc=0
            RESPONSE="$(rt_call POST /v1/store/append \
                --query "store=reasoning-bank" \
                --body-string "$BODY")" || rc=$?
            if [ "$rc" = "0" ]; then _print_record "$RESPONSE"; exit 0; fi
            if [ "$rc" = "2" ]; then
                if [ -n "${RESPONSE:-}" ]; then printf '%s\n' "$RESPONSE" >&2; fi
                exit 1
            fi
        fi
        rt_no_daemon_error "reasoning-bank-add.sh";;
    *) exit $rc;;
esac
