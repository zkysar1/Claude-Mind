#!/usr/bin/env bash
# Lifetime substantive-hit rates for the given recurring goals
# (/agent-completion-report step 13). See recurring-hit-rates.py.
# Usage: recurring-hit-rates.sh <goal-id> [<goal-id> ...]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/recurring-hit-rates.py" "$@"
