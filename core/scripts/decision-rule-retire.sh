#!/usr/bin/env bash
# Decision Rules retire wrapper (tree-conservation plan, Phase 3 item 6).
# Dispatches to decision-rule-retire.py. See reflect-maintain/SKILL.md Step 2.55.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/decision-rule-retire.py" "$@"
