#!/usr/bin/env bash
# respond-partner-refresh.sh: respond Step 4c (partner context refresh with liveness verdicts and a turn marker) in one call.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/respond-partner-refresh.py" "$@"
