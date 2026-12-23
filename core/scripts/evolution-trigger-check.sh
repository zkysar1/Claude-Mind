#!/usr/bin/env bash
# evolution-trigger-check.sh: compute the performance-based evolution triggers that have data (accuracy_drop, consecutive_losses).
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/evolution-trigger-check.py" "$@"
