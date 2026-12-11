#!/usr/bin/env bash
# lane-trace.sh - the PM-first lane trace in one call, and the claim-step advisory ().
# Engine: lane_trace.py (pure compose and advisory logic; tests in tests/test_lane_trace.py).
#
#   bash core/scripts/lane-trace.sh --goal <id> --verdict <V> --eligible <N> --why "<reason>" [--rederived "<premise>"] [--dry-run]
#   bash core/scripts/lane-trace.sh --advisory --goal-file -     # claim JSON on stdin; always exits 0
#   bash core/scripts/lane-trace.sh --hold --goal <id> [--override-reason R]   # exit 10 holds a claim
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_python_launcher.sh"
PYLAUNCH="$(rt_python_launcher)" || PYLAUNCH=python3
# shellcheck disable=SC2086
exec $PYLAUNCH "$SCRIPT_DIR/lane_trace.py" "$@"
