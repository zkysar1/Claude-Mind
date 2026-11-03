#!/usr/bin/env bash
# Open user-participant goals, read from the LIVE store () - thin wrapper.
# Prints the count and the open goals whose participants contain "user" for the
# user-goal recap (aspirations-consolidate Step 8.7, consolidation-housekeeping
# Step 8.7, respond "User Goal Reminders"). Read-only. The bounded compact summary
# those sites used to read hid most of these goals.
# See core/scripts/open-user-goals.py for full docs.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/open-user-goals.py" "$@"
