#!/usr/bin/env bash
# retrieval-drift -- what a fresh shallow retrieval holds that is newer than the work's start.
# Called by aspirations-execute Phase 4.05 (long-execution.md) and respond Step 5.5; rules in the .py.
#   bash core/scripts/retrieval-drift.sh --query "<category>" (--since <stamp> | --goal <goal-id>) [--result-chars N] [--diary]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/retrieval-drift.py" "$@"
