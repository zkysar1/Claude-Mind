#!/usr/bin/env bash
# team-state-session-end.sh — /aspirations-consolidate Step 8.87's mechanical half: publish
# the session-end row as nested leaves, check no key was lost, refresh critical_blockers
# from goal-selector's bottlenecks. --help.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/team-state-session-end.py" "$@"
