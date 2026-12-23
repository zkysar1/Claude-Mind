#!/usr/bin/env bash
# Print the run ordinal a per-run record is keyed on (): the integer the
# draw seam (retrieve.sh) and the close seam (iteration-close.sh do_verify) export
# to a world's hook as MIND_GOAL_RUN. Fail-open: any failure prints a WARN on
# stderr and nothing on stdout, exit 0. See goal-run-number.py for the rule.
#
# --print-title prints "<number><TAB><title>" from the same record read (item 370);
# the number may be empty there, and a failed read still prints nothing.
#
# Usage: goal-run-number.sh --goal <id> --at draw|close [--status completed|blocked]
#                           [--print-title]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
# Hand python a native path (). iteration-close.sh sources
# _platform.sh, so do_verify runs this with MSYS_NO_PATHCONV=1 inherited: MSYS
# then passes _paths.sh's /c/... form through unconverted, Windows python cannot
# open the .py, and the close's world hook gets no MIND_GOAL_RUN. No cygpath
# off Windows.
if command -v cygpath >/dev/null 2>&1; then
    CORE_ROOT="$(cygpath -m "$CORE_ROOT")"
fi
exec python3 "$CORE_ROOT/scripts/goal-run-number.py" "$@"
