#!/usr/bin/env bash
# turn-wait.sh <goal-id> [--every SECONDS] [--timeout-min MINUTES]
# Run as a BACKGROUND task: it ends when an open merge TURN names the goal (). The
# sequencer's wake leaves a claimed goal alone, so a holder hears of its TURN only from its own watch.
# Exit 0 TURN open, 3 gave up (timeout), 4 board unreadable, 2 usage.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck disable=SC1091
source "$SCRIPT_DIR/_paths.sh"
# shellcheck disable=SC1091
source "$SCRIPT_DIR/_platform.sh"
exec python3 "$CORE_ROOT/scripts/turn_open.py" "$@"
