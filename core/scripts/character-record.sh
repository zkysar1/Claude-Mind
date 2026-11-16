#!/usr/bin/env bash
# character-record.sh -- the game-character loop's light record of one goal run.
#
#   bash core/scripts/character-record.sh [--source world|agent] <goal-id> done|failed "<one line>"
#
# done:   aspirations-complete-by.sh (a recurring goal advances lastAchievedAt and its counts;
#         a one-shot goal closes).
# failed: deferred_until 30 minutes out, so the loop does not pick the goal straight back.
# Both:   one execution-diary line. Prints one JSON line; exits 1 when a write fails.
# --source is the queue character-next.sh named; without it an id found in both queues is refused.
# Contract: core/config/conventions/character-loop.md. Code: character-loop.py.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
exec python3 "$CORE_ROOT/scripts/character-loop.py" record "$@"
