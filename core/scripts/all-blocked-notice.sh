#!/usr/bin/env bash
# all-blocked-notice.sh — /aspirations-all-blocked B7.1's mechanical half: is the
# all-blocked notice due, and its blocker summary (check, default, read-only); or
# record that it went out (record). --help.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/all-blocked-notice.py" "$@"
