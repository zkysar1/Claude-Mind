#!/usr/bin/env bash
# start-handoff.sh -- the last step of an autonomous /start: which skill runs next ().
#
# WHY: this choice was one 1,300-character shell line in start/SKILL.md that the model had to copy whole. In two of
# nine recorded runs the model copied only its last branch. Those Minds' profiles name the game-character loop, but
# they were sent to /boot and gave their body no goal. A choice the model has to retype is a choice it can cut short
# (guard-399), so the skill makes one short call and this script chooses.
#
# The choice, in order:
#   1. a stop is pending                -> Skill(aspirations-graceful-stop)
#   2. V2_ENABLED=1                     -> Skill(v2-run), once init-mind.sh and the persona write landed.
#   3. loop_profile is game-character   -> Skill(character-loop), once init-mind.sh and the persona write landed.
#                                          init-mind.sh can seed profile.yaml on a first boot, so the profile is read
#                                          again after it.
#   4. anything else, and any step above that could not be read or failed -> Skill(boot), which runs both steps itself
#
# Rationale (WHY it branches): core/config/rationale/start-handoff-stop-route.md
# Rationale (WHY game-character skips /boot): core/config/rationale/character-loop.md
#
# Only /start calls this script: it runs init-mind.sh and writes persona-active, and both are /start's alone
# (.claude/rules/user-interaction.md). init-mind.sh can run for minutes: give the call a 600000 ms timeout.
#
# Usage:
#   bash core/scripts/start-handoff.sh --agent <name>
#
# Output: the marker is printed LAST, after whatever the steps print: a "/start COMPLETE" line, then one
# "NEXT ACTION REQUIRED" line that names the skill. For Skill(boot) that line starts with this run's first aspire while a
# body is owed one.
#
# TEST INJECTION: the child wrappers are resolved through $START_SCRIPTS_DIR when it is non-empty, as in
# start-state-writes.sh (core/scripts/tests/test_start_handoff.py). Production callers MUST NOT set it.
#
# Exit codes: 0 the marker was printed; 1 bad usage (no marker).

set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR/../.."

CALL_DIR="${START_SCRIPTS_DIR:-$SCRIPT_DIR}"
_cw() { bash "$CALL_DIR/$1" "${@:2}"; }

AGENT=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --agent) AGENT="${2-}"; shift $(( $# >= 2 ? 2 : 1 ));;
        *) echo "[start-handoff] unknown arg: $1" >&2; exit 1;;
    esac
done
if [ -z "$AGENT" ]; then echo "[start-handoff] ERROR: --agent is required" >&2; exit 1; fi

# The child wrappers resolve the agent from MIND_AGENT; an explicit --agent wins over any ambient binding.
export MIND_AGENT="$AGENT"

_is_character() { [ "$(_cw loop-profile-get.sh)" = game-character ]; }

_told_at_each_start() {
    # What a Mind with a body kept from before, ahead of its first act (). The small loop prints its own.
    _cw body-manners.sh kept || true
    # What a Mind with a body is told about its home's files; nothing without one (). Not in CLAUDE.md: every Mind loads that.
    _cw body-manners.sh home-files || true
}

if _cw session-signal-exists.sh stop-requested; then
    echo "═══ /start COMPLETE — $AGENT STOP PENDING ═══"
    echo "NEXT ACTION REQUIRED: invoke Skill(aspirations-graceful-stop) NOW, not Skill(boot) — a stop was raised during /start."
elif [ "${V2_ENABLED:-}" = 1 ] && [ "$(_cw loop-profile-get.sh)" = v2 ] && _cw init-mind.sh "$AGENT" && _cw session-persona-set.sh true; then
    _told_at_each_start
    echo "═══ /start COMPLETE — $AGENT RUNNING (v2) ═══"
    echo "NEXT ACTION REQUIRED: invoke Skill(v2-run) NOW, not Skill(boot). Do NOT summarize."
elif _is_character && _cw init-mind.sh "$AGENT" && _is_character && _cw session-persona-set.sh true; then
    echo "═══ /start COMPLETE — $AGENT RUNNING (game-character) ═══"
    echo "NEXT ACTION REQUIRED: invoke Skill(character-loop) NOW, not Skill(boot). Do NOT summarize."
else
    _told_at_each_start
    # The run's first aspire, when it is due: /boot and /prime can outlast the time a vessel gives for it.
    # Rationale (WHY it is asked for before /boot): core/config/rationale/first-aspire.md
    FIRST="$(_cw body-manners.sh first)"
    AHEAD=""
    if [ -n "$FIRST" ]; then
        printf '%s\n' "$FIRST"
        AHEAD="1. Send the ONE aspire that FIRST asks for above: your body waits for it, and /boot takes minutes. 2. Then "
    fi
    echo "═══ /start COMPLETE — $AGENT RUNNING (autonomous) ═══"
    echo "NEXT ACTION REQUIRED: ${AHEAD}invoke Skill(boot) NOW — the non-optional terminal step of autonomous /start. Do NOT summarize what /start did and do NOT ask the user to confirm booting; invoking /start WAS the authorization."
fi
exit 0
