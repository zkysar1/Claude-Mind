#!/usr/bin/env bash
# Flag goals whose deferred_until is PAST while a structured-defer marker
# persists (deferred_readiness selector pollution). Detective by default; --apply
# files ONE per-member-deduplicated re-gate Investigate () and closes
# moot audit goals (). It never edits a drifted goal. See the
# defer-drift-check.py docstring for full semantics and the  incident.
# Sibling pattern: precondition-defer-recheck.sh (detective),
# reason-less-blocked-check.sh (apply family).
#
# Usage: defer-drift-check.sh [--apply] [--output json|human] [--min-hours-past N]
#                             [--investigate-aspiration asp-NNN]
#                             [--retire-limit N] [--retire-quiet-hours H]
#                             [--retire-budget-seconds S]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
exec python3 "$CORE_ROOT/scripts/defer-drift-check.py" "$@"
