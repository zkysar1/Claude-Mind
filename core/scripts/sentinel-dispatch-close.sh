#!/usr/bin/env bash
# sentinel-dispatch-close.sh: stamp the dispatch slot, optionally log the observation, verified-clear the sentinel.
# Usage: sentinel-dispatch-close.sh --slot SLOT [--observe GATE_ID --caller TEXT [--extra-keys k1,k2]]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/sentinel-dispatch-close.py" "$@"
