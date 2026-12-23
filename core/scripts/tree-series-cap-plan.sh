#!/usr/bin/env bash
# tree-series-cap-plan.sh — measure an append-only tree series node against the Read cap and,
# over the high mark, name the oldest `### ` entries to archive. Writes nothing; --help.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/tree-series-cap-plan.py" "$@"
