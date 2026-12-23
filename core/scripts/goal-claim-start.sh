#!/usr/bin/env bash
# goal-claim-start.sh: loop digest Phase 4's partner check and pickup probe (pre) and post-claim markers (post).
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/goal-claim-start.py" "$@"
