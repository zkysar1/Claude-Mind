#!/usr/bin/env bash
# Make /prime's coordination, forge, reasoning and insights reads and print the
# rendered lines. See prime-board-lines.py.
# Usage: prime-board-lines.sh [--selftest]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/prime-board-lines.py" "$@"
