#!/usr/bin/env bash
# apply-goal-done.sh -- close the sweep's "Apply:" goals whose source board post is done ().
#
#   apply-goal-done.sh [--apply] [--cap N] [--goal <id>]... [--json] [--verbose]
#
# A dry run unless --apply: it prints what would close and why not for the rest. See the docstring
# of apply_goal_done.py for the evidence rules, the decision per kind and the close path.
#
# Exit: 0 plan, or every attempted close landed | 1 a close failed | 2 usage | 3 board or queue unreadable.
set -euo pipefail
APPLY_DONE_HOME="$(cd "$(dirname "$0")" && pwd)"   # not SCRIPT_DIR: _paths.sh rebinds it (guard-5093)
source "$APPLY_DONE_HOME/_paths.sh"
cd "$PROJECT_ROOT"
[ -f "$APPLY_DONE_HOME/apply_goal_done.py" ] || { echo "apply-goal-done.sh: apply_goal_done.py missing beside this wrapper" >&2; exit 9; }
exec python3 "$APPLY_DONE_HOME/apply_goal_done.py" "$@"
