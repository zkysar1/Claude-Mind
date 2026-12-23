#!/usr/bin/env bash
# outcome-class.sh: Phase 4-post's routine-or-deep classification for one executed goal (read-only).
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/outcome-class.py" "$@"
