#!/usr/bin/env bash
# claim-quiet-report.sh — READ-ONLY report: how long held goals go without a
# progress signal (claim take-back change 3, step one). Writes nothing.
#
# Usage:
#   bash core/scripts/claim-quiet-report.sh [--board-days N] [--repo PATH]... [--json]
#
# Exit: 0 every source read; 1 report printed but a source was unreadable;
#       2 usage error or the goal store unreadable.
# Design, signals and coverage: the docstring of core/scripts/claim-quiet-report.py.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/claim-quiet-report.py" "$@"
