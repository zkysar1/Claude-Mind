#!/usr/bin/env bash
# Append a worker Body's spark, experience or encoding capture with goal_id
# and category filled and the lane's shape checked. See worker-capture.py.
# Usage: worker-capture.sh --lane spark|exp|encoding --goal G [--category C] --fields-file F|-
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/worker-capture.py" "$@"
