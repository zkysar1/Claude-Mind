#!/usr/bin/env bash
# sprint-plan-store-check.sh — read every goal a sprint plan names back from the store with
# --full and report each field that does not read as the plan says, and any live
# defer_reason. Reads only. See sprint-plan-store-check.py --help.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/sprint-plan-store-check.py" "$@"
