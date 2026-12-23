#!/usr/bin/env bash
# Reflect triggers: what /reflect Steps 0.3-0.36 decide from the strategy file. Thin wrapper — see .py for docs.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/reflect-triggers.py" "$@"
