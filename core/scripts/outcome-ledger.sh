#!/usr/bin/env bash
# outcome-ledger.sh -- read-only view of the outcome ledger (world/knowledge/outcomes.yaml).
#
#   outcome-ledger.sh status [--json]   level vs required, live goals per lane, ORPHANED, NO SUCCESSOR, PREMATURE
#   outcome-ledger.sh why <goal-id>     the outcome a goal serves, and through which lane
#   outcome-ledger.sh validate          schema, unknown aspiration ids, depends_on cycles (exit 1 on errors)
#
# Pure CLI, no daemon route: it only reads. An absent ledger prints "inert" and exits 0.
# Convention: core/config/conventions/outcome-ledger.md
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
source "$HERE/_paths.sh"

case "${1:-}" in
    -h|--help|"") sed -n '2,9p' "$0"; exit 0 ;;
esac

# Hand python a native path (), as liveness-check.sh does.
_ol_py="$HERE/outcome-ledger.py"
if command -v cygpath >/dev/null 2>&1; then _ol_py="$(cygpath -m "$_ol_py")"; fi
python3 "$_ol_py" --world-dir "$WORLD_PATH" "$@"
