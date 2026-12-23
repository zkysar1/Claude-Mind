#!/usr/bin/env bash
# knowledge-debt-sweep -- plan and apply the mechanical steps of the knowledge-debt sweep.
# Called by aspirations-consolidate Step 2.25 and encode-session Lane 1.5; rules in the .py
# and core/config/encoding-protocol-digest.md Section E.
#   bash core/scripts/knowledge-debt-sweep.sh plan
#   bash core/scripts/knowledge-debt-sweep.sh apply [--resolved KEY,...] [--dry-run]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/knowledge-debt-sweep.py" "$@"
