#!/usr/bin/env bash
# Velocity window: newest improvement-velocity entries for evolve and boot. Thin wrapper — see .py for docs.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/velocity-window.py" "$@"
