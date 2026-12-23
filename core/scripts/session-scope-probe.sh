#!/usr/bin/env bash
# session-scope-probe.sh: the /encode-session Phase 1 state probes in one call.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/session-scope-probe.py" "$@"
