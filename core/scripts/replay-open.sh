#!/usr/bin/env bash
# The fixed calls that open every /replay (Step 1) in one call: save the candidate
# pool, draw the batch from it, and read the two experience lists, each block with
# its own exit code. See replay-open.py.
# Usage: replay-open.sh --pool-out FILE [--category CAT] [--n N]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/replay-open.py" "$@"
