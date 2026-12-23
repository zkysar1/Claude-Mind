#!/usr/bin/env bash
# skill-gap-disposition-sweep -- the disposition sweep rule ().
# Surfaces high-value forge-ready gaps that no forge goal tracks and no
# disposition decides. The rule is declared in core/config/skill-gaps.yaml
# (disposition_sweep); the sweep never writes the gap store (write lane:
# reducer-only encoding). Documented in skill-gap-disposition-sweep.py.
#
#   bash core/scripts/skill-gap-disposition-sweep.sh [--json]
#
# Exit 0 = no undecided gaps in scope,
#      1 = undecided gaps remain (a caller may gate on it),
#      2 = could not evaluate.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/skill-gap-disposition-sweep.py" "$@"