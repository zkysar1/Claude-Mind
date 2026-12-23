#!/usr/bin/env bash
# learning-gate-cadence.sh — the learning gate's cadence checks in one line:
# periodic reflection (every 5 closes), the full-cycle obligation and the
# memory-curation scan (every 20 closes), from the loop_state counters.
# Called by iteration-close.sh --phase learning-gate. See learning-gate-cadence.py.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/learning-gate-cadence.py" "$@"
