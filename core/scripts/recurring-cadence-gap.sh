#!/usr/bin/env bash
# Recurring cadence gap: sprint-planning L4 lived-cadence numbers. Thin wrapper — see .py for docs.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/recurring-cadence-gap.py" "$@"
