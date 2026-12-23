#!/usr/bin/env bash
# completion-report.sh: the completion report's window (Phase 1), gather (Phase 2) and close (Phases 5-5.5) steps in one call each.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/completion-report.py" "$@"
