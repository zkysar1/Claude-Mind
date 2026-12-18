#!/usr/bin/env bash
# Thin wrapper around goal-title-check.py — the goal-title standard
# (core/config/conventions/goal-titles.md) from the command line. Read-only.
#
# Usage:
#   bash core/scripts/goal-title-check.sh check "<title>" [--json]
#   bash core/scripts/goal-title-check.sh report [--days N] [--samples K] [--json]
#
# check: exit 0 clean, 1 when the title breaks a rule.
# report: exit 0, or 3 when no gate-firings store can be read.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/goal-title-check.py" "$@"
