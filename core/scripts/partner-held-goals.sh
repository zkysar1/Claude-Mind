#!/usr/bin/env bash
# partner-held-goals.sh: which goals a partner holds (in_flight + in_flight_bodies), from one team-state read.
# Usage: partner-held-goals.sh check --goal-id G --source S
#        echo '<ranked goals JSON list>' | partner-held-goals.sh filter
#        partner-held-goals.sh filter --from-walk   (the rows the last pace walk --top N showed)
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/partner-held-goals.py" "$@"
