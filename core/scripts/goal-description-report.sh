#!/usr/bin/env bash
# Thin wrapper around goal-description-report.py — measures goal descriptions
# (length, running logs, references where the task should be) before a
# description standard is written. Reads the goal queues through the daemon.
# Read-only.
#
# Usage:
#   bash core/scripts/goal-description-report.sh [--source world|agent|both]
#        [--all-statuses] [--include-recurring] [--samples K] [--json]
#
# Exit 0, or 3 when a requested queue could not be read.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/goal-description-report.py" "$@"
