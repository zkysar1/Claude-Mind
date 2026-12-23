#!/usr/bin/env bash
# blocker-share.sh — each known blocker's share of the pending queue, for
# /aspirations-evolve Step 2.5's over-30% check.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/blocker-share.py" "$@"
