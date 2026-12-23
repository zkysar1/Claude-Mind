#!/usr/bin/env bash
# routine-question-pick.sh — aspirations-state-update Step 5r: pick the
# routine-lens question for a routine goal (stable rotation by goal id and
# achieved count). Prints {index, count, question}.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/routine-question-pick.py" "$@"
