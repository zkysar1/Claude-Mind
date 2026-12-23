#!/usr/bin/env bash
# outcome-snapshot-save.sh — copy world outcome-metrics.yaml to the agent's
# session/last-outcome-snapshot.yaml (plain copy, fresh mtime) and confirm the copy's
# updated_at matches the live file's. --help.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/outcome-snapshot-save.py" "$@"
