#!/usr/bin/env bash
# loop-state-restore.sh: the orchestrator's loop-state restore (first iteration: defaults + session_count bump; session_count on every path).
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/loop-state-restore.py" "$@"
