#!/usr/bin/env bash
# turn-wait.sh <goal-id> [--every SECONDS] [--timeout-min MINUTES] [--takeover MINUTES] [--pr REPO#N]
# Run as a BACKGROUND task: it ends when an open merge TURN names the goal (). The
# sequencer's wake leaves a claimed goal alone, so a holder hears of its TURN only from its own watch.
# --pr: end only on the TURN of that PR: a goal may carry several PRs, each with its own TURN
# ().
# It ends too when a merge record names the change: the merge job landed it in a set, without a TURN.
# --takeover: your READY names another session to take the turn. End only when a TURN of the goal
# is still unstarted that many minutes before its start-by, so you can start it (). A TURN
# that waits unstarted keeps it past --timeout-min.
# Exit 0 TURN open, 5 merged already, 3 gave up (timeout), 4 board unreadable, 2 usage.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck disable=SC1091
source "$SCRIPT_DIR/_paths.sh"
# shellcheck disable=SC1091
source "$SCRIPT_DIR/_platform.sh"
exec python3 "$CORE_ROOT/scripts/turn_open.py" "$@"
