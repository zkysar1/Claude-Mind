#!/usr/bin/env bash
# cross-session-scan.sh — /boot Step 5C's cross-session window: the last N
# journal sessions' goal ids joined to goal categories and hypothesis accuracy.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/cross-session-scan.py" "$@"
