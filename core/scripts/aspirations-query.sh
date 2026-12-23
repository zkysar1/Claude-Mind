#!/usr/bin/env bash
# DAEMON-ONLY as of 2026-05-14. No Python CLI fallback. See:
#   .claude/rules/no-python-cli-fallback.md
#   world/knowledge/tree/system/daemon-only-architecture.md
# Targeted goal query — searches both world and agent queues, returns matching goals.
# Lightweight alternative to loading the full aspirations-compact.json into context.
#
# UNION-ONLY BY DESIGN — THERE IS NO --source FLAG ().
# This wrapper ALWAYS returns the union of the world and agent queues. The
# endpoint builds `sources` from both stores unconditionally and 404s only if
# NEITHER exists (mind_api/src/endpoints/aspirations_query.py). To scope a
# result to one queue, filter CLIENT-SIDE on the per-row `source` key that every
# row already carries (guard-2588) — do not reach for a flag.
#   WHY THIS IS SPELLED OUT: `--source` was accepted and silently discarded for
#   as long as this wrapper existed, so `--source world` and `--source agent`
#   returned BYTE-IDENTICAL output (measured 2026-08-07: md5
#   2e0542d676104b01abe8b33f75affd7d, 15543388 bytes, both invocations). A
#   caller that ran both and SUMMED them double-counted every number — that
#   published 456 fleet closes against a true 228, and both halves looked
#   internally consistent. The `-*)` refusal below is what makes the mistake
#   loud instead of plausible (guard-2986).
#
# Migrated for Phase B PR 6. Daemon path: rt_call /v1/aspirations/query.
set -euo pipefail

_RUNTIME_SELF="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$_RUNTIME_SELF/../.." && pwd)"
CORE_ROOT="$PROJECT_ROOT/core"

# Shared unknown-flag refusal (). Sourced BEFORE _runtime.sh so the
# refusal is cheap and cannot be masked by a daemon failure.
# shellcheck disable=SC1091
source "$CORE_ROOT/scripts/_argv_strict.sh"
# ONE literal, referenced by BOTH the --help arm and the refusal (
# fresh-eyes F-002) — two strings that must agree is the drift surface the
# refusal exists to remove.
_ACCEPTED_FLAGS="--goal-status <status> | --goal-field <name> <value> | --title-contains <substr> | --description-contains <substr> | --full"

# A filter that cannot be applied as asked is refused (). The QUERY
# builder below skips an empty filter, so a missing or empty value used to widen
# the answer, and `--goal-field <name>` with no value matched only records whose
# field is literally "". An explicit empty --goal-field VALUE is still an exact
# match on "", so it stays accepted.
_refuse_unapplied() {
    {
        printf '%s: %s — refusing.\n' "$(basename "$0")" "$1"
        printf '  A missing or empty value used to be dropped, and the query answered a\n'
        printf '  different question with exit status 0 (g-115-5437).\n'
        printf '  Accepted flags: %s\n' "$_ACCEPTED_FLAGS"
    } >&2
    exit 2
}

# REFUSE a repeated single-value flag (). The four filter flags below
# each hold ONE value; a second occurrence silently overwrote the first, so
# `--goal-field id g-1 --goal-field id g-2` answered as if only g-2 was asked.
# The caller cannot tell which value survived. Refuse with exit 2.
_refuse_repeated_flag() {
    {
        printf '%s: %s was given more than once — refusing.\n' "$(basename "$0")" "$1"
        printf '  A repeated single-value flag silently kept the LAST value, so the query\n'
        printf '  answered a different question than the caller asked (g-115-16159).\n'
        printf '  Accepted flags: %s\n' "$_ACCEPTED_FLAGS"
    } >&2
    exit 2
}

GOAL_STATUS=""
GOAL_FIELD_NAME=""
GOAL_FIELD_VALUE=""
TITLE_CONTAINS=""
DESC_CONTAINS=""
FULL=0

# Repetition guards (): each single-value flag may appear at most once.
_SEEN_GOAL_STATUS=0
_SEEN_GOAL_FIELD=0
_SEEN_TITLE_CONTAINS=0
_SEEN_DESC_CONTAINS=0

# Value-arg pattern: "${2-}" + safe shift; see retrieve.sh for rationale.
# --goal-field takes TWO values, so it gets a three-tier shift guard (same
# as --child-path in tree-read.sh).
while [[ $# -gt 0 ]]; do
    case "$1" in
        --goal-status)
            [ "$_SEEN_GOAL_STATUS" = 0 ] || _refuse_repeated_flag "--goal-status"
            _SEEN_GOAL_STATUS=1
            GOAL_STATUS="${2-}"
            argv_strict_refuse_flaglike_value "$(basename "$0")" --goal-status \
                "$GOAL_STATUS" "$_ACCEPTED_FLAGS"
            [ -n "$GOAL_STATUS" ] || _refuse_unapplied "--goal-status needs a non-empty <status>"
            shift $(( $# >= 2 ? 2 : 1 ));;
        --title-contains)
            [ "$_SEEN_TITLE_CONTAINS" = 0 ] || _refuse_repeated_flag "--title-contains"
            _SEEN_TITLE_CONTAINS=1
            TITLE_CONTAINS="${2-}"
            argv_strict_refuse_flaglike_value "$(basename "$0")" --title-contains \
                "$TITLE_CONTAINS" "$_ACCEPTED_FLAGS"
            [ -n "$TITLE_CONTAINS" ] || _refuse_unapplied "--title-contains needs a non-empty <substr>"
            shift $(( $# >= 2 ? 2 : 1 ));;
        --description-contains)
            # Substring over the goal's `description` body (). Matches
            # SERVER-side against the raw record, so it needs no --full — the
            # six-key projection limit (guard-4824) governs what comes BACK, not
            # what can be filtered ON. Same semantics as --title-contains so
            # there is one shape to learn.
            [ "$_SEEN_DESC_CONTAINS" = 0 ] || _refuse_repeated_flag "--description-contains"
            _SEEN_DESC_CONTAINS=1
            DESC_CONTAINS="${2-}"
            argv_strict_refuse_flaglike_value "$(basename "$0")" --description-contains \
                "$DESC_CONTAINS" "$_ACCEPTED_FLAGS"
            [ -n "$DESC_CONTAINS" ] || _refuse_unapplied "--description-contains needs a non-empty <substr>"
            shift $(( $# >= 2 ? 2 : 1 ));;
        --goal-field)
            [ "$_SEEN_GOAL_FIELD" = 0 ] || _refuse_repeated_flag "--goal-field"
            _SEEN_GOAL_FIELD=1
            GOAL_FIELD_NAME="${2-}"
            GOAL_FIELD_VALUE="${3-}"
            # BOTH slots, not just the value: `--goal-field --full pending` eats the
            # flag as the NAME and is just as silent as eating it as the value.
            argv_strict_refuse_flaglike_value "$(basename "$0")" '--goal-field <name>' \
                "$GOAL_FIELD_NAME" "$_ACCEPTED_FLAGS"
            argv_strict_refuse_flaglike_value "$(basename "$0")" '--goal-field <value>' \
                "$GOAL_FIELD_VALUE" "$_ACCEPTED_FLAGS"
            # After the flaglike checks, so a flag in either slot keeps its own message.
            [ $# -ge 3 ] && [ -n "$GOAL_FIELD_NAME" ] \
                || _refuse_unapplied "--goal-field needs two arguments, a non-empty <name> then a <value>"
            shift $(( $# >= 3 ? 3 : ($# >= 2 ? 2 : 1) ));;
        --full)
            # Boolean flag (no value): full-record read mode ().
            # Translated to the full=true query param after the filter check below,
            # so --full alone (no filter) still hits the "filter required" error.
            FULL=1; shift;;
        -h|--help)
            # BEFORE the -*) arm: --help is a `-*` token, and refusing it with
            # exit 2 would be a regression the refusal introduced rather than a
            # defect it fixed (). Help exits 0.
            # The `form` arg deliberately does NOT restate the flag list: this
            # wrapper has no positionals, so a spelled-out form would be a second
            # copy of $_ACCEPTED_FLAGS that must agree with it — the exact drift
            # surface the single-literal rule above exists to remove (found by
            # fresh-eyes on this goal's own diff).
            # 4th arg (): the default projection is invisible from the
            # flag list, and guessing it wrong is a MEASURED failure — a caller
            # filtered on created_at, which the projection does not emit, and
            # read the resulting nothing as "no goals". Naming the six keys here
            # is the cheap half of that fix; the loud half is the endpoint's
            # unknown_goal_field refusal.
            #
            # The `extra` slot is the right home for this and a leading printf
            # block is not, even though argv_strict_help exits 0 as its last act:
            # the helper has ALWAYS taken a 4th arg and prints it after the flag
            # list, which is where a reader looks for notes.
            argv_strict_help "$(basename "$0")" "<at least one filter> [--full]" \
                "$_ACCEPTED_FLAGS" \
"  A positional, a flag missing its value, or an empty value (the --goal-field VALUE
  excepted) is REFUSED with exit 2 (g-115-5437).
  Default projection emits SIX keys: goal_id, asp_id, source, title, status, category.
  A row with source=agent additionally carries read_from=peer-mirror-unverified when
  this box does not hold that agent dir's runner claim (g-115-9276): the row came from
  a mirror that is structurally behind the store of record, whose MISSING rows are
  always the newest — read it authoritatively with backend-cat.sh before deciding on it.
  Its ABSENCE means 'not known to be unverifiable', never 'verified'.
  Anything else (created_at, priority, defer_reason, claimed_by, ...) requires --full.
  --goal-field matches the RAW record, so it filters on fields the projection does
  not show; the identifier there is \`id\`, and \`goal_id\` is accepted as an alias.
  A name no record carries is REFUSED, not answered with an empty array.
  --description-contains searches the description BODY. Use it for dedup probes:
  the duplication gate that refuses a filing reads descriptions, so a title-only
  check is narrower than the refusal and differently-worded siblings look novel.";;
        -*)
            # REFUSE (). Every unrecognized flag used to land in a
            # write-only PASSTHROUGH array, so the query silently answered a
            # BROADER question than the caller asked and still exited 0. Measured
            # costs of that silence: `--source` returned the union either way
            # (2x inflation in a published fleet count, guard-2986); `--asp-id`
            # returned 1539 rows where 44 matched — 35x wrong, in the direction
            # that manufactured a crisis; `--goal-title-contains` returned 942
            # rows identical to no filter at all, 157x over-broad (guard-694).
            # An over-broad answer never looks like a failure, which is why this
            # has to fail loudly rather than be documented.
            argv_strict_refuse_unknown "$(basename "$0")" "$1" "$_ACCEPTED_FLAGS";;
        *)
            # REFUSE (). This wrapper takes ZERO positionals. A stray one used
            # to be shifted away, so `--goal-status blocked EXTRA` answered exactly like
            # the call without EXTRA. Callers were enumerated before refusing
            # (guard-1562): no executed call in the tracked tree, the world scripts or
            # the Python callers passes one.
            argv_strict_refuse_extra_positional "$(basename "$0")" "$1" 0 "$_ACCEPTED_FLAGS";;
    esac
done

source "$CORE_ROOT/scripts/_runtime.sh"

# A field filter whose value is a goal id asks "which goals have <name> == <id>",
# and its empty answer reads like "goal <id> has no <name>": measured 2026-11-20, a
# worker session guessed 72 field names this way, 171 calls in 25 minutes. When that
# shape comes back empty, say on stderr, after the body, what the empty list means.
# stdout stays byte-identical and the exit code is unchanged; other shapes stream.
_FIELD_HINT=0
if [ -n "$GOAL_FIELD_NAME" ] && [ "$GOAL_FIELD_NAME" != id ] && [ "$GOAL_FIELD_NAME" != goal_id ] \
    && [[ "$GOAL_FIELD_VALUE" =~ ^g-[0-9]{3}-[0-9]+$ ]]; then
    _FIELD_HINT=1
fi
_query() {
    if [ "$_FIELD_HINT" != 1 ]; then
        rt_call GET /v1/aspirations/query --query "$QUERY"
        return
    fi
    local out qrc=0
    # The trailing x carries rt_call's own trailing newlines through the substitution.
    out=$(rt_call GET /v1/aspirations/query --query "$QUERY"; r=$?; printf x; exit "$r") || qrc=$?
    out=${out%x}
    printf '%s' "$out"
    if [ "$qrc" = 0 ] && [ "$(printf '%s' "$out" | tr -d '[:space:]')" = "[]" ]; then
        echo "aspirations-query.sh: no goal has $GOAL_FIELD_NAME == $GOAL_FIELD_VALUE. --goal-field filters goals by a field's value; it does not print a field. To read goal $GOAL_FIELD_VALUE itself: aspirations-query.sh --goal-field id $GOAL_FIELD_VALUE --full" >&2
    fi
    return "$qrc"
}

QUERY=""
if [ -n "$GOAL_STATUS" ]; then
    QUERY="goal_status=$(rt_url_encode "$GOAL_STATUS")"
fi
if [ -n "$GOAL_FIELD_NAME" ]; then
    [ -n "$QUERY" ] && QUERY+="&"
    QUERY+="goal_field_name=$(rt_url_encode "$GOAL_FIELD_NAME")"
    QUERY+="&goal_field_value=$(rt_url_encode "$GOAL_FIELD_VALUE")"
fi
if [ -n "$TITLE_CONTAINS" ]; then
    [ -n "$QUERY" ] && QUERY+="&"
    QUERY+="title_contains=$(rt_url_encode "$TITLE_CONTAINS")"
fi
if [ -n "$DESC_CONTAINS" ]; then
    [ -n "$QUERY" ] && QUERY+="&"
    QUERY+="description_contains=$(rt_url_encode "$DESC_CONTAINS")"
fi

if [ -z "$QUERY" ]; then
    echo "Error: at least one filter is required (--goal-status, --goal-field, --title-contains, or --description-contains)." >&2
    exit 1
else
    # --full appends full=true ONLY when a filter is present (QUERY non-empty),
    # so --full alone falls through to the filter-required error above ().
    if [ "$FULL" = "1" ]; then QUERY+="&full=true"; fi
    rc=0
    _query || rc=$?
fi

case $rc in
    0) exit 0;;
    2) exit 1;;
    3)
        # DAEMON-ONLY (2026-05-14 cutover): no Python CLI fallback.
        if rt_try_autospawn; then
            rc=0
            _query || rc=$?
            if [ "$rc" = "0" ]; then exit 0; fi
        fi
        rt_no_daemon_error "aspirations-query.sh";;
    *)
        exit $rc;;
esac
