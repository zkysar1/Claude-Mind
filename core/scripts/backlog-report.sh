#!/usr/bin/env bash
# backlog-report.sh — render the sprint-planning backlog (the /backlog-report skill).
# Usage: backlog-report.sh [--out PATH | --stdout]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/backlog-report.py" "$@"
