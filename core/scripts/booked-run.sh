#!/usr/bin/env bash
# booked-run.sh -- a run with a booked length. Contract: core/config/conventions/booked-run.md
#
#   booked-run.sh active-until
#       Print the booked end and exit 0 while the booking holds the run's own brakes; else exit 1.
#   booked-run.sh tick [--apply] [--final] [--reason <text>] [--json]
#       One idempotent pass: the plan, a queued next step, today's progress note.
#       The precheck always-run lane runs it; the graceful stop runs it with --final.
#
# With no booking file both answer without starting Python.
set -uo pipefail
# pwd -W hands native python a C:/ path on Windows even under a caller that exported
# MSYS_NO_PATHCONV=1 (which stops /c/ conversion, so python cannot open the script).
_SELF="$(cd "$(dirname "$0")" && { pwd -W 2>/dev/null || pwd; })"
# shellcheck source=/dev/null
source "$_SELF/_paths.sh" 2>/dev/null || true
BOOKING="${BOOKED_RUN_FILE:-${PROJECT_ROOT:-$_SELF/../..}/booking/booking.json}"
if [ ! -f "$BOOKING" ]; then
    case "${1:-}" in
        active-until) exit 1 ;;
        tick) printf '{"status": "no-booking", "filed": 0, "notes_written": 0, "failed": []}\n'; exit 0 ;;
    esac
fi
exec python3 "$_SELF/booked_run.py" "$@"
