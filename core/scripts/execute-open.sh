#!/usr/bin/env bash
# execute-open.sh: the fixed calls that open every goal's execution (target state, pre-execution, integrate, unblock intake, forged menu).
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/execute-open.py" "$@"
