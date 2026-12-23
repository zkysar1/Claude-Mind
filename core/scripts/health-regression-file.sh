#!/usr/bin/env bash
# health-regression-file.sh: file the goals a health-regression verdict asks for (precheck Phase 0.5h).
# Usage: echo "$verdict" | health-regression-file.sh   |   health-regression-file.sh --verdict-file F
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/health-regression-file.py" "$@"
