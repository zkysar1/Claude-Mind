#!/usr/bin/env bash
# goal-failure-counter.sh: circuit-breaker counter pair (aspirations loop Phase 5.3 / 5.5).
# Usage: goal-failure-counter.sh record --goal-id G --verify-outcome V [--outcome deep|routine]
#        goal-failure-counter.sh reset | read
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/goal-failure-counter.py" "$@"
