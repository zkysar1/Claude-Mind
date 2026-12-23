#!/usr/bin/env bash
# Decision Rules promote wrapper: lists (--plan) and promotes (--apply --ids) mature rules to guardrails.
# Dispatches to decision-rule-promote.py. See core/config/reflect-maintain-modes/curate-memory.md Step 2.5.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/decision-rule-promote.py" "$@"
