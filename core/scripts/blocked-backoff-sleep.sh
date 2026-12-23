#!/usr/bin/env bash
# blocked-backoff-sleep.sh — all-blocked Step B7: pick the backoff sleep
# (dry-idle curve or the legacy schedule), set blocked_sleep_until, advance
# consecutive_blocked_sleeps under the WM lock, stamp the marker, diary row.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/blocked-backoff-sleep.py" "$@"
