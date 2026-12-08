#!/usr/bin/env bash
# character-record.sh -- the game-character loop's light record of one goal run.
#
#   bash core/scripts/character-record.sh [--source world|agent] <goal-id> sent "<the aspire's goal phrase>"
#   bash core/scripts/character-record.sh [--source world|agent] [--body-entry <logId>:<seq>] <goal-id> done "<one line>"
#   bash core/scripts/character-record.sh [--source world|agent] <goal-id> failed "<one line>"
#   bash core/scripts/character-record.sh --learn "<one line>"
#
# Give the call a 600000 ms Bash timeout, as for character-next.sh: a done that cites the body log reads it
# and writes twice (at most 205 s; the default is 120 s).
# sent:   the aspire just sent for the goal, as its body_aspire {phrase, sent_at}. The goal is then held
#         30 minutes while the body's proof is awaited. Never done right after an aspire: the world taking
#         an aspire is not the body achieving it.
# done:   aspirations-complete-by.sh (a recurring goal advances lastAchievedAt and its counts; a one-shot
#         goal closes), sent as X-Mind-Body-Role character. With --body-entry, the body log's goal entry
#         for the waiting aspire (outcome done, origin mind, its phrase, written after the send) is read
#         and checked, and the evidence row is written to outcome_note first. Without it, done is refused
#         while an aspire's 30-minute wait is open (exit 6), and otherwise closes with no proof.
# failed: deferred_until 30 minutes out, so the loop does not pick the goal straight back.
# --learn: keeps the line in the Mind's own reasoning bank and journal, with no goal (character-next.sh asks for
#         one with its learn row). --learn comes first.
# All:    one execution-diary line. Prints one JSON line, and the exit code is the same fact:
#         0 recorded | 3 nothing sent | 4 written, diary line missing | 5 write sent, outcome unknown
#         | 6 no proof: the body log does not back this done, nothing written
#         (1 is a crash and 2 a usage error). After 3, 4 or 5 do not repeat the act and do not run this
#         command again: a write that may have landed is checked by reading the store, never by resending.
#         After 6 the detail says what would prove it, or when the wait ends.
# --source is the queue character-next.sh named; without it an id found in both queues is refused.
# Contract: core/config/conventions/character-loop.md. Code: character-loop.py.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
# guard-161: UTF-8 stdio, and no MSYS rewriting of a note that starts with "/". A Claude Code session
# gets both from its env; a loop run by another harness does not, so this file sets them.
source "$(cd "$(dirname "$0")" && pwd)/_platform.sh"
# The framework's clock posture (TZ=UTC): the retry time a failed record writes, and the time a sent record
# writes, are naive stamps on it; the body log's entry times are UTC.
export TZ=UTC
if [ "${1:-}" = "--learn" ]; then
  shift
  exec python3 "$CORE_ROOT/scripts/character-loop.py" learn -- "$@"
fi
exec python3 "$CORE_ROOT/scripts/character-loop.py" record "$@"
