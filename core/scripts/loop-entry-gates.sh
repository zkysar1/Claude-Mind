#!/usr/bin/env bash
# loop-entry-gates.sh: the orchestrator's four loop-entry gates (Phases -1.5 to -1.35), in order.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/loop-entry-gates.py" "$@"
