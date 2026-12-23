#!/usr/bin/env bash
# felt-sense-window.sh — the felt-sense Lane 7 window count: closes since the
# last sweep, split by aspiration and work_class, beside the run at the tail.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/felt-sense-window.py" "$@"
