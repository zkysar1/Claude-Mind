#!/usr/bin/env bash
# boot-report.sh — the boot report's readiness gates (Step 3) and its journal
# block (Step 11), computed from the stores instead of by the model.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/boot-report.py" "$@"
