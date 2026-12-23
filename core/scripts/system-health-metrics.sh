#!/usr/bin/env bash
# system-health-metrics.sh — agent-completion-report Step 11: the six system
# health readings (11a-11f) and the System Health verdict, as one JSON object.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/system-health-metrics.py" "$@"
