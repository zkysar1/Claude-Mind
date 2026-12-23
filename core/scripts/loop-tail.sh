#!/usr/bin/env bash
# loop-tail -- loop digest Phase 8-stop, the Phase 8.8 cadence pair and Phase 10, in one read-only call.
# One line per probe (STOP, TREE, EVOLVE, the CTX banner on a fire, STATE), then one JSON line.
# rc 10 a stop is requested (nothing after STOP ran), 0 otherwise.
#   bash core/scripts/loop-tail.sh
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/loop-tail.py" "$@"
