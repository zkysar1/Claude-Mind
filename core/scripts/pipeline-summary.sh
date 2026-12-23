#!/usr/bin/env bash
# Pipeline summary: boot Step 4 stage, active and 48h tables. Thin wrapper — see .py for docs.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/pipeline-summary.py" "$@"
