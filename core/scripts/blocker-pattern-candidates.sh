#!/usr/bin/env bash
# blocker-pattern-candidates.sh — the blocker patterns aspirations-all-blocked
# B6.7 Target 1 synthesizes Unblock aspirations for: blocked goals grouped by
# blocker class, minus patterns an open aspiration covers and the configured
# exclusions, largest first, capped at three. Read-only; fails closed
# (empty candidates, degraded:true) when a source cannot be read.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/blocker-pattern-candidates.py" "$@"
