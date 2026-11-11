#!/usr/bin/env bash
# Print the run ordinal a per-run record is keyed on (): the integer the
# draw seam (retrieve.sh) and the close seam (iteration-close.sh do_verify) export
# to a world's hook as MIND_GOAL_RUN. Fail-open: any failure prints a WARN on
# stderr and nothing on stdout, exit 0. See goal-run-number.py for the rule.
#
# Usage: goal-run-number.sh --goal <id> --at draw|close [--status completed|blocked]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
exec python3 "$CORE_ROOT/scripts/goal-run-number.py" "$@"
