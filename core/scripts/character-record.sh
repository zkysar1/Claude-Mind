#!/usr/bin/env bash
# character-record.sh -- the game-character loop's light record of one goal run.
#
#   bash core/scripts/character-record.sh [--source world|agent] <goal-id> done|failed "<one line>"
#
# done:   aspirations-complete-by.sh (a recurring goal advances lastAchievedAt and its counts;
#         a one-shot goal closes).
# failed: deferred_until 30 minutes out, so the loop does not pick the goal straight back.
# Both:   one execution-diary line. Prints one JSON line, and the exit code is the same fact:
#         0 recorded | 3 nothing sent | 4 goal written, diary line missing | 5 write sent, outcome unknown
#         (1 is a crash and 2 a usage error). After any non-zero exit do not repeat the act and do not run
#         this command again: a write that may have landed is checked by reading the store, never by resending.
# --source is the queue character-next.sh named; without it an id found in both queues is refused.
# Contract: core/config/conventions/character-loop.md. Code: character-loop.py.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
# guard-161: UTF-8 stdio, and no MSYS rewriting of a note that starts with "/". A Claude Code session
# gets both from its env; a loop run by another harness does not, so this file sets them.
source "$(cd "$(dirname "$0")" && pwd)/_platform.sh"
# The framework's clock posture (TZ=UTC): the retry time a failed record writes is a naive stamp on it.
export TZ=UTC
exec python3 "$CORE_ROOT/scripts/character-loop.py" record "$@"
