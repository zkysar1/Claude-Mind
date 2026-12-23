#!/usr/bin/env bash
# pipeline-dashboard.sh — the boot report's stage table, active rows and
# accuracy figures as one JSON line, instead of the model counting records.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/pipeline-dashboard.py" "$@"
