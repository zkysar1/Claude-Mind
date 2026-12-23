#!/usr/bin/env bash
# priority-dashboard.sh — /priority-review's gather, mismatch and render phases.
# Usage: priority-dashboard.sh build [--no-mismatch]
# See priority-dashboard.py for what it reads and writes.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/priority-dashboard.py" "$@"
