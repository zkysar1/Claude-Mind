#!/usr/bin/env bash
# tree-lint.sh — /reflect --full-cycle Step 7 tree health lint: one JSON object
# (stale high-retrieval nodes, entity cross-reference candidates, nodes over
# K_max*2 children) from one read of _tree.yaml. --apply flags the top stale
# nodes into knowledge_debt's free slots and sets growth_state on wide nodes.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/tree-lint.py" "$@"
