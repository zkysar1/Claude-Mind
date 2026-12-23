#!/usr/bin/env bash
# reflection-roi-record.sh — /reflect --full-cycle 5.7/5.8: append the ROI row, check it, trim the
# log to its last 20 after a journal check, recompute reflection_effectiveness_by_type. --help.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/reflection-roi-record.py" "$@"
