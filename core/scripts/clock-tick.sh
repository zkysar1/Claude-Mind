#!/usr/bin/env bash
# clock-tick.sh - one tick of the core clock (core/scripts/clock.py): the command that the timer installed by
# clock-install.sh runs every minute.
# usage: clock-tick.sh [--box NAME] [--dry-run]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
# Keep the two machine-local logs bounded: past 1 MB, keep the newest quarter.
LOG_DIR="${CLOCK_STATE_DIR:-$CORE_ROOT/logs/clock}"
for log in "$LOG_DIR/tick.log" "$LOG_DIR/run-errors.log"; do
    if [ -f "$log" ] && [ "$(wc -c < "$log")" -gt 1048576 ]; then
        tail -c 262144 "$log" > "$log.tmp" && cat "$log.tmp" > "$log"
        rm -f "$log.tmp"
    fi
done
exec python3 "$CORE_ROOT/scripts/clock.py" tick "$@"
