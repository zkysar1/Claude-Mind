#!/usr/bin/env bash
# domain-health.sh — the boot report's per-L1 domain health table (Step 6c),
# computed from the tree and core/config/tree.yaml instead of by the model.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/domain-health.py" "$@"
