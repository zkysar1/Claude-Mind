#!/usr/bin/env bash
# sq018-lane.sh — sq-018 step 2.5 lane-depth gate: the lane census, the route, and the
# drain append (through goal-field-append.sh). LLM-reduction inventory item 319.
# Subcommands: route [--json] | append --drain <id> --from <id> --check "..." --why "...".
# See core/scripts/sq018-lane.py for the defect history, the threshold and exit codes.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/sq018-lane.py" "$@"
