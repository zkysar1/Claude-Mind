#!/usr/bin/env bash
# depth-estimate.sh — wrapper for depth-estimate.py (aspirations-execute Phase 3.95).
#
# Exists so the skill can invoke the estimator as `bash core/scripts/depth-estimate.sh`
# instead of naming the .py directly (guard-350: `bash <file>.py` makes bash parse the
# Python docstring as shell).
#
# Reads the goal object JSON on stdin and prints the estimate JSON on stdout.
# Exit 2 means the input was not a JSON object.
# --goal <id> --source <world|agent> --apply reads the goal itself, writes both
# fields and prints one line (exit 3: goal unreadable; exit 4: NOT WRITTEN), plus
# Phase 3.96's "Gate 2: on|off|unknown (<why>)" line on a deep tier.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/depth-estimate.py" "$@"
