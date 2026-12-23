#!/usr/bin/env bash
# causal-enabler-link -- link this goal's experience record to the earlier one that enabled it.
# Called by aspirations-execute Phase 4.27; rules in the .py.
#   bash core/scripts/causal-enabler-link.sh --goal <goal-id> --source-goal <goal-id> [--dry-run]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/causal-enabler-link.py" "$@"
