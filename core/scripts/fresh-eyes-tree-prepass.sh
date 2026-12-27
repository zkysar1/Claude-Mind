#!/usr/bin/env bash
# /fresh-eyes-tree --cadence pre-pass — thin wrapper.
# See core/scripts/fresh-eyes-tree-prepass.py for the checks and the verdict line,
# and for --briefing (the Phase 2.1-2.4 readings in one call).
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/fresh-eyes-tree-prepass.py" "$@"
