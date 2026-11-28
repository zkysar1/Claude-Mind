#!/usr/bin/env bash
# reconcile-tree-wedge.sh — one-command repair of a class-(a) (merge-registered) own-cloud
# tree-node wedge (). Classify, then ADOPT / fenced LOCAL_WINS, or surface a true UNION.
#
# Usage: reconcile-tree-wedge.sh (--path <abs path | world/...> | --from-streaks [--min-streak N]) [--apply]
#   Dry-run by default: prints one JSON report per path with its verdict and writes nothing.
#   --apply repairs: archives the overwritten side, writes, reads back byte-verified, flushes,
#   and confirms the path left the conflict-streak map.
# Exit: 0 repaired / in sync / dry-run, 2 usage, 3 not applicable (class (b), not own-cloud),
#       4 UNION or other hand-decision, 5 repair did not verify.
# Class (b) paths (no merge handler) are /reconcile-owncloud-conflicts's lane; this refuses them.
# Detail and the recipe it encodes: core/scripts/reconcile_tree_wedge.py (guard-4778, rb-10220).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
source "$HERE/_paths.sh"

exec python3 "$HERE/reconcile_tree_wedge.py" "$@"
