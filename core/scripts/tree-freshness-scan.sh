#!/usr/bin/env bash
# tree-freshness-scan.sh: pre-scan touched tree nodes for the Tree Freshness Sweep (encoding digest C2).
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/tree-freshness-scan.py" "$@"
