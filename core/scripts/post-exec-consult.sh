#!/usr/bin/env bash
# post-exec-consult.sh: Phase 4.1's guardrail consult and error check for one executed goal.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/post-exec-consult.py" "$@"
