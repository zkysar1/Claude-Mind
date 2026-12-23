#!/usr/bin/env bash
# tree-growth-check.sh — growth triggers for one tree node after a write: one
# line of JSON (action maintain|none) instead of reading tree.yaml and the
# decompose-candidate list. --apply sets growth_state ready_to_split.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/tree-growth-check.py" "$@"
