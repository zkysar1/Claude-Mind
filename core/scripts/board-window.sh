#!/usr/bin/env bash
# board-window.sh — the completion report's board channels, read, parsed,
# zero-checked and capped as one JSON line, instead of the model doing it.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/board-window.py" "$@"
