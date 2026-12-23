#!/usr/bin/env bash
# conclusion-audit.sh — the `conclusions` WM slot: due and weak open
# conclusions (learning-gate Q4), the Step 2.7 tally (consolidate), and
# resolve / extend after a re-probe.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/conclusion-audit.py" "$@"
