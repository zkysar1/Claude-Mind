#!/usr/bin/env bash
# select-batch-plan.sh — /aspirations-select's zone batching and self-alignment trigger:
# read context-budget.json (no fallback), build the batch from ranked_goals (JSON list on
# stdin, or --ranked-ids looked up in the last pace walk's saved rows), and say whether
# the alignment check fires; --banner prints the CTX banner first. Writes nothing. --help.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/select-batch-plan.py" "$@"
