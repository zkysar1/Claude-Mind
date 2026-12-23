#!/usr/bin/env bash
# reflect-self-stats.sh — arithmetic half of /reflect-on-self.
# Usage: reflect-self-stats.sh calibration
#        reflect-self-stats.sh patterns [--min-n N] [--max-ids N]
#        reflect-self-stats.sh heuristic-usage [--today YYYY-MM-DD]
# See reflect-self-stats.py for what each computes and the exit codes.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/reflect-self-stats.py" "$@"
