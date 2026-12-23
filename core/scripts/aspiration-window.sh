#!/usr/bin/env bash
# aspiration-window.sh — aspirations completed in a report window, read from
# all four stores and placed by each stamp's own granularity, as one JSON line.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/aspiration-window.py" "$@"
