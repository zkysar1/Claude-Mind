#!/usr/bin/env bash
# groom-demote.sh — park ONE pending goal back in the candidate tier, ledgered.
#
#   groom-demote.sh --goal <id> --evidence "<why it is not needed now>"
#                   [--source world|agent] [--dry-run]
#
# The one sanctioned way from pending back to candidate (goal-intake-management.md
# §2). The engine refuses a HIGH, recurring, resolve, claimed or owner-waiting goal,
# a goal on a lane the routing gate never parks, and a goal another open goal waits
# on; it appends its own §5 row (verdict demote, from pending). Undo: a promote.
#
# Exit: 0 applied | 4 stale (no longer pending) | 6 refused or invalid argument |
#       7 partial | 1 error | 9 wrapper plumbing. Full contract: groom.py.
set -euo pipefail
GROOM_HOME="$(cd "$(dirname "$0")" && pwd)"   # not SCRIPT_DIR: _paths.sh rebinds it (guard-5093)
source "$GROOM_HOME/_paths.sh"
cd "$PROJECT_ROOT"
[ -f "$GROOM_HOME/groom.py" ] || { echo "groom-demote.sh: groom.py missing beside this wrapper" >&2; exit 9; }
# The client's own 30 s ceiling (_rt.py) is shorter than the daemon's slow writes under load: the write
# commits, the client dies before a demote's §5 row (, , ).
export RT_CURL_TIMEOUT="${RT_CURL_TIMEOUT:-150}"
exec python3 "$GROOM_HOME/groom.py" demote "$@"
