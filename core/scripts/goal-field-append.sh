#!/usr/bin/env bash
# goal-field-append — append text to ONE goal TEXT field, idempotently.
#
#   goal-field-append.sh [--source world|agent] <goal-id> <field> <marker> [<text>]
#                        [--value-file <path> | --value-stdin] [--skip-if-present <token>]...
#
# The eight per-store append helpers this repo already has (wm-append,
# journal-append, evolution-log-append, decision-rules-append,
# health-ledger-append, meta-log-append, mind-append) all exist because their
# store's SET wrapper replaces rather than appends. Goal fields had no such
# helper, so every annotate-an-existing-record write was a hand-rolled
# read-modify-write (zeta rolled the same one four times in one session).
#
# THIS IS DELIBERATELY A SCRIPT, NOT AN --append FLAG on
# aspirations-update-goal.sh. That wrapper hand-rolls its parser and ends in a
# silent `-*) PASSTHROUGH+=("$1")` arm, so an unrecognized flag is dropped and
# the next token is promoted into the value slot — rc=0, full record echoed,
# field destroyed (guard-2460 / guard-1047 / guard-1488). guard-2525 says
# "never pass --append" for exactly that reason. A distinct script name cannot
# be swallowed by a PASSTHROUGH arm.
#
# Strict argv (guard-1047's measured discriminator: this wrapper DOES source
# _argv_strict.sh, so an unknown flag is refused with exit 2 rather than
# silently sliding a path into the value slot). --value-file / --value-stdin
# carry long text safely.
#
# Rationale, refusals, and the verification contract: goal-field-append.py.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"

# --- Mind-store write guard ( OUTCOME 3) -----------------------
# Researcher (and unmarked-default-researcher) subagent contexts are refused
# before any store write; fail-open on identification error AND on an absent
# guard script (a sandbox copy or a half-promoted tree, ). Role rule:
# core/config/conventions/agent-spawning.md. One shared module (guard-2676).
if [ -f "$CORE_ROOT/scripts/subagent-write-guard.sh" ] \
   && ! bash "$CORE_ROOT/scripts/subagent-write-guard.sh" "$0"; then exit 3; fi
source "$CORE_ROOT/scripts/_platform.sh"

# --source is extracted BEFORE the strict parse (argv_strict_parse refuses any
# flag it does not know). Everything else stays strict. --help is answered here
# too: argv_strict_parse's own help prints only an arity count, with neither
# --source nor the positionals, so callers who typed it went to read the source
# (guard-4406; two worker Bodies, 2026-11-05).
source "$CORE_ROOT/scripts/_argv_strict.sh"
declare -a SRC=()   # empty unless typed: goal-field-append.py tells a named queue from the default
declare -a REST=()
declare -a SKIP=()
while [ $# -gt 0 ]; do
    case "$1" in
        --source)     SRC=(--source "${2-}"); shift $(( $# >= 2 ? 2 : 1 ));;
        --source=*)   SRC=(--source "${1#--source=}"); shift;;
        --skip-if-present)   SKIP+=(--skip-if-present "${2-}"); shift $(( $# >= 2 ? 2 : 1 ));;
        --skip-if-present=*) SKIP+=(--skip-if-present "${1#--skip-if-present=}"); shift;;
        -h|--help)    argv_strict_help "goal-field-append.sh" \
                          "[--source world|agent] <goal-id> <field> <marker> [<text>]" \
                          "--source world|agent, --value-file <path>, --value-stdin, --skip-if-present <token> (repeatable)" \
                          "  <marker> is a BARE token; the script wraps it as [appended:<marker>]."$'\n'"  Give long text with --value-file <path> or --value-stdin in place of <text>.";;
        *)            REST+=("$1"); shift;;
    esac
done

argv_strict_parse "goal-field-append.sh" 4 "${REST[@]+"${REST[@]}"}"

GOAL_ID="${ARGV_POS[0]-}"
FIELD="${ARGV_POS[1]-}"
MARKER="${ARGV_POS[2]-}"

if [ -z "$GOAL_ID" ] || [ -z "$FIELD" ] || [ -z "$MARKER" ]; then
    echo "Usage: goal-field-append.sh [--source world|agent] <goal-id> <field> <marker> [<text>]" >&2
    echo "       (or supply the text via --value-file <path> / --value-stdin)" >&2
    echo "       <marker> is a BARE token — this script wraps it as [appended:<marker>]." >&2
    echo "                Passing the wrapped form is REFUSED (exit 2): it would write a" >&2
    echo "                doubled sentinel and break the idempotency key." >&2
    exit 2
fi

TEXT="$(argv_strict_resolve_value "goal-field-append.sh" "${ARGV_POS[3]-}")"

rc=0
python3 "$CORE_ROOT/scripts/goal-field-append.py" \
    ${SRC[@]+"${SRC[@]}"} ${SKIP[@]+"${SKIP[@]}"} "$GOAL_ID" "$FIELD" "$MARKER" "$TEXT" || rc=$?
# A --value-file staged in the bound agent's temp/: once the record reads back
# with its text, record it as encoded so /drain-temp moves it out instead of
# reviewing it. Fail-open, and silent for any file outside temp/.
if [ "$rc" -eq 0 ] && [ -n "${ARGV_VALUE_FILE:-}" ]; then
    python3 "$CORE_ROOT/scripts/temp-saved-note.py" record --file "$ARGV_VALUE_FILE" \
        --goal "$GOAL_ID" --caller goal-field-append.sh || true
fi
exit "$rc"
