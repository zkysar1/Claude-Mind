#!/usr/bin/env bash
# iteration-artifacts-count -- reasoning-bank entries a goal wrote since an anchor (a floor of --artifacts-count).
# Called by iteration-close.sh do_state_update and the state-update-audit digest; rules in the .py.
#   bash core/scripts/iteration-artifacts-count.sh --goal <id> --since <iso>
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/iteration-artifacts-count.py" "$@"
