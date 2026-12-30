#!/usr/bin/env bash
# goal-framework-scope -- the framework files ONE goal touched (sq-018 step 1 of aspirations-spark).
# Branch (a): the goal's own commits by SUBJECT in the last 48h; branch (b): the working tree, with
# PRIOR-GOAL labels by mtime. Empty stdout = no framework file. Detail: goal-framework-scope.py.
#
#   bash core/scripts/goal-framework-scope.sh <goal-id> [--started-at ISO] [--json]
#   bash core/scripts/goal-framework-scope.sh --session [--sid SID] [--json]   (encode-session Lane 5.1)
#
# Exit 0 = answered (empty included), 2 = usage, or no git work tree and no --started-at
# (--session: 2 = git unreadable, printed as FRAMEWORK: UNREADABLE).
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/goal-framework-scope.py" --repo "$PROJECT_ROOT" "$@"
