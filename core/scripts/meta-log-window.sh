#!/usr/bin/env bash
# Meta-log window: newest records grouped for evolve Step 0.7. Thin wrapper — see .py for docs.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/meta-log-window.py" "$@"
