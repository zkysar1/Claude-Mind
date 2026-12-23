#!/usr/bin/env bash
# idle-yield.sh: the idle path's commit, wake stamp and diary row before its background sleep.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/idle-yield.py" "$@"
