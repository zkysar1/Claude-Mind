#!/usr/bin/env bash
# Close detector-filed Investigate goals (reason-less-blocked audits,
# cadence-stale audits) once their detector reports the condition resolved —
# registry-keyed on each detector's EXACT origin_signal (never title prose).
# See detector-audit-resolution-sweep.py for the full docstring.
# Report-only by default; --apply marks candidates as skipped with outcome_note
# "detector-filed condition resolved without action needed".
#
# Usage: detector-audit-resolution-sweep.sh [--apply] [--output json|human]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
exec python3 "$CORE_ROOT/scripts/detector-audit-resolution-sweep.py" "$@"
