#!/usr/bin/env bash
# hypothesis-due-list.sh — /review-hypotheses Mode 1's due list: active + measurement-pending, micro
# dropped, the three-line census and the date-granular resolution time filter. Read-only. --help.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/hypothesis-due-list.py" "$@"
