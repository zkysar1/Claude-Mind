#!/usr/bin/env bash
# Replay marker floor: /replay Step 3 permutation floor and controls. Thin wrapper — see .py for docs.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/replay-marker-floor.py" "$@"
