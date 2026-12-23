#!/usr/bin/env bash
# Skill co-invoke for one goal: aspirations-execute Phase 4.28, from the skill gate's ledgers. Thin wrapper — see .py for docs.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/skill-coinvoke-goal.py" "$@"
