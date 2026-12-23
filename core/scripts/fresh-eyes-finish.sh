#!/usr/bin/env bash
# fresh-eyes rituals: Phase 4 staging path and the closing stamp/read-back/archive/post — thin wrapper.
# See core/scripts/fresh-eyes-finish.py for the steps, their order and the exit codes.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/fresh-eyes-finish.py" "$@"
