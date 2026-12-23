#!/usr/bin/env bash
# depth-calibration.sh — wrapper for depth-calibration.py (reflect-on-outcome Step 0.75).
#
# Exists so the skill can invoke the calibration step as `bash core/scripts/depth-calibration.sh`
# instead of naming the .py directly (guard-350: `bash <file>.py` makes bash parse the
# Python docstring as shell).
#
# Reads the Step 0.75 input JSON on stdin, or with --goal <id> --outcome-class <class>
# [--source <world|agent>] builds it from the goal record and the execution diary, and
# prints the verdict JSON on stdout.
# Exit 2 means the input was not a JSON object or bad arguments; 3 (--goal) an unreadable goal.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/depth-calibration.py" "$@"
