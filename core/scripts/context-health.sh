#!/usr/bin/env bash
# context-health.sh — the boot report's context-health checks (stale and
# corrected-cited nodes, declining patterns, contradictions, unreliable
# sources, context quality, temporal validity) as one JSON line.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/context-health.py" "$@"
