#!/usr/bin/env bash
# user-push-classify.sh — wrapper for user-push-classify.py (Step 8.77).
#
# Exists so the state-update digest can invoke the classifier as `bash
# core/scripts/user-push-classify.sh` instead of naming the .py directly
# (guard-350: `bash <file>.py` makes bash parse the Python docstring as shell).
#
# Reads the Step 8.77 input JSON on stdin and prints the verdict JSON on stdout.
# Exit 2 means the input was not a JSON object.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/user-push-classify.py" "$@"
