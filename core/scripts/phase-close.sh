#!/usr/bin/env bash
# phase-close.sh: loop digest Phase 4 and Phase 6 ends, the checkpoint stamp and the
# phase-end diary marker in one call. Exit 3 when either half failed; both are reported.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/phase-close.py" "$@"
