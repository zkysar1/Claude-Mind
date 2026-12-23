#!/usr/bin/env bash
# skill-gap-deferral-recheck -- re-check deferred-to-goal skill gaps against their tracker goals.
# Called by aspirations-spark Phase 6.5 and aspirations-evolve Step 9; rules in the .py.
#   bash core/scripts/skill-gap-deferral-recheck.sh [--gap GAP_ID]
#   bash core/scripts/skill-gap-deferral-recheck.sh --apply GAP_ID [--title-confirmed]
#   bash core/scripts/skill-gap-deferral-recheck.sh --apply-all
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/skill-gap-deferral-recheck.py" "$@"
