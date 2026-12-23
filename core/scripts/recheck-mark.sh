#!/usr/bin/env bash
# recheck-mark.sh: write one 0.5k recheck marker line on an open, unclaimed owner goal.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/recheck-mark.py" "$@"
