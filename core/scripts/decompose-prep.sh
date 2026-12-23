#!/usr/bin/env bash
# decompose-prep.sh — lookup half of /decompose (Steps 1, 1.5 and 4).
# Usage: decompose-prep.sh <goal-id> [--source world|agent]
# See decompose-prep.py for the routes and the JSON it prints.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/decompose-prep.py" "$@"
