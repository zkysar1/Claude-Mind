#!/usr/bin/env bash
# goal-retrieval-manifest -- the closing goal's own retrieval manifest (state, pattern ids, utilization_pending).
# Called by aspirations-spark Phase 6.5 and aspirations-learning-gate Phase 9.5; states in the .py.
#   bash core/scripts/goal-retrieval-manifest.sh --goal-id <goal-id> [--manifest <path>]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/goal-retrieval-manifest.py" "$@"
