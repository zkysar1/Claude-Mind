#!/usr/bin/env bash
# tree-distill-apply.sh: /tree distill steps 2-7. Archive (verified), rewrite keeping
# Decision Rules / Verified Values byte for byte, then one batch (growth_state + propagate).
# Usage: echo "<summary>" | tree-distill-apply.sh --key K --node-path <md> [--keep-section "## H"] [--dry-run]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/tree-distill-apply.py" "$@"
