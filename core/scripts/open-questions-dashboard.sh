#!/usr/bin/env bash
# open-questions-dashboard.sh — /open-questions' scan and render phases.
# Usage: open-questions-dashboard.sh build [--no-refresh]
# See open-questions-dashboard.py for what it reads.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/open-questions-dashboard.py" "$@"
