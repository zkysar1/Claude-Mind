#!/usr/bin/env bash
# forge-registry-audit.sh: run every /forge-skill check audit, print one JSON verdict.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/forge-registry-audit.py" "$@"
