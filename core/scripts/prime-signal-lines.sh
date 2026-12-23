#!/usr/bin/env bash
# Render /prime's Boredom line and pending-encodings block from loop_state
# and the last 30 minutes of encoding posts. See prime-signal-lines.py.
# Usage: prime-signal-lines.sh [--agent NAME] [--json]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/prime-signal-lines.py" "$@"
