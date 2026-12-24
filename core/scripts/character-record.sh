#!/usr/bin/env bash
# character-record.sh -- the game-character loop's light record of one goal run.
#
#   bash core/scripts/character-record.sh [--source world|agent] <goal-id> sent "<the aspire's goal phrase>"
#   bash core/scripts/character-record.sh [--source world|agent] [--body-entry <logId>:<seq>] <goal-id> done "<one line>"
#   bash core/scripts/character-record.sh [--source world|agent] <goal-id> failed "<one line>"
#   bash core/scripts/character-record.sh --learn --body-entry <logId>:<seq> "<one line about an act>"
#   bash core/scripts/character-record.sh --learn --reaction <envelope-id> --body-entry <logId>:<seq> "<one line>"
#   bash core/scripts/character-record.sh --learn --not-an-act "<one line that is not about an act>"
#   bash core/scripts/character-record.sh --promote <rb-id> [<rb-id> ...]
#
# The flags may stand anywhere in the command, also after the note or the line (character-loop.py, _in_order).
# Give the call a 600000 ms Bash timeout, as for character-next.sh: a done that cites the body log reads it
# and writes twice (at most 205 s; the default is 120 s).
# sent:   the aspire just sent for the goal, as its body_aspire {phrase, sent_at}. The goal is then held
#         30 minutes while the body's proof is awaited. Never done right after an aspire: the world taking
#         an aspire is not the body achieving it. Run it in the aspire's own command, after &&.
# done:   aspirations-complete-by.sh (a recurring goal advances lastAchievedAt and its counts; a one-shot
#         goal closes), sent as X-Mind-Body-Role character. With --body-entry, the body log's goal entry
#         for the waiting aspire (outcome done, origin mind, its phrase, written after the send) is read
#         and checked, and the evidence row is written to outcome_note first. Without it, done is refused
#         while an aspire's 30-minute wait is open (exit 6). After that wait it records a lapse and closes
#         nothing ("recorded": "lapsed"): a one-shot goal is set expired, a recurring goal skips this cycle
#         (deferred_until one interval out; lastAchievedAt and its counts stay). With no aspire sent, done
#         closes with no proof. A goal that was closed since the aspire stays as it is: a done that cites its entry is
#         written on the aspire alone.
# failed: deferred_until 30 minutes out, so the loop does not pick the goal straight back.
# An upkeep goal of the framework stays as it is too, for the loop closes it itself: sent is taken only for an aspire that
#         the body's own mark shows, and what became of it is written on the aspire alone. (The game-character loop is
#         offered none, and there a record of one, or of a goal filed among them, is refused.)
# --learn: keeps the line in the Mind's own reasoning bank and journal, with no goal (character-next.sh asks for
#         one with its learn row). It takes one of two flags. A line about an act cites the
#         body-log goal entry that measured it (--body-entry, read and checked as for done; the citation is kept at
#         the end of the line); a line that is not about an act says --not-an-act. Neither: exit 6, nothing kept.
#         --reaction <envelope-id> cites a member's answer to the act: an id, kept beside the entry citation and
#         never in place of it, and never the reaction's words. A reaction with no --body-entry proves nothing
#         (exit 6); so does a line that carries a quotation mark, because it repeats someone's answer instead of
#         saying the lesson in the Mind's own. A player's name and a whisper cannot be checked from an id and stay
#         with the skill's rule and the convention (core/config/conventions/character-loop.md).
# --promote: keeps the named kept lines for good, one knowledge-tree node each, where the recall step reads them
#         (character-next.sh offers them with its consolidate row). Only a line that cites its body-log entry.
# All:    one execution-diary line. Prints one JSON line, and the exit code is the same fact:
#         0 recorded | 3 nothing sent | 4 written, diary line missing | 5 write sent, outcome unknown
#         | 6 no proof: the body log does not back this done, nothing written
#         | 7 refused (--learn only): the reasoning bank answered and did not take the line, so it is not kept
#         (1 is a crash and 2 a usage error). After 3, 4 or 5 do not repeat the act and do not run this
#         command again: a write that may have landed is checked by reading the store, never by resending.
#         After 6 the detail says what would prove it, or when the wait ends. A --learn is the exception to
#         both: its detail says when it may be run once more (the bank has not confirmed the line), and after
#         7 the lesson may be kept in other words.
# --source is the queue character-next.sh named; without it an id found in both queues is refused (an upkeep goal's id
# that a goal of the character's own has too is the own goal's).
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
  # The flags before the line are read here; character-loop.py finds one that was typed after it.
  flags=()
  while [ $# -gt 0 ]; do
    case "$1" in
      --body-entry) flags+=("$1"); shift; if [ $# -gt 0 ]; then flags+=("$1"); shift; fi ;;
      --reaction) flags+=("$1"); shift; if [ $# -gt 0 ]; then flags+=("$1"); shift; fi ;;
      --not-an-act) flags+=("$1"); shift ;;
      *) break ;;
    esac
  done
  exec python3 "$CORE_ROOT/scripts/character-loop.py" learn ${flags[@]+"${flags[@]}"} -- "$@"
fi
if [ "${1:-}" = "--promote" ]; then
  shift
  exec python3 "$CORE_ROOT/scripts/character-loop.py" promote -- "$@"
fi
exec python3 "$CORE_ROOT/scripts/character-loop.py" record "$@"
