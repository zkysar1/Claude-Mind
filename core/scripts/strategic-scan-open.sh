#!/usr/bin/env bash
# strategic-scan-open.sh — aspirations-strategic-scan Step 0, Step 0.5 and S1's
# sensor read in one call: runs load-conventions.sh (the skill's front-matter
# names), strategic-scan-world.sh ensure --record and strategic-scan-sensors.sh
# --json --fleet --entries 3 --coverage, each unchanged under its own timeout,
# and prints each one's output verbatim under a header carrying its rc; a child
# that fails, times out or cannot start is headed NOT RUN. Always exits 0
# (fail-open); 2 on bad arguments. Dispatches to strategic-scan-open.py; see its
# docstring.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/strategic-scan-open.py" "$@"
