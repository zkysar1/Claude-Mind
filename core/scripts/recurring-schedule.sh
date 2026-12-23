#!/usr/bin/env bash
# recurring-schedule -- interval, last run, next due and state of every open recurring goal.
# Called by /boot (Step 0, Step 7 table, Step 8 alert); states in the .py.
#   bash core/scripts/recurring-schedule.sh
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/recurring-schedule.py" "$@"
