#!/usr/bin/env bash
# aspiration-plan-check.sh -- is a project filed with a plan, and do a goal's children carry what it promised?
#
#   echo '<aspiration JSON>' | aspiration-plan-check.sh [--output json|human]
#   echo '{"parent": {...}, "children": [...]}' | aspiration-plan-check.sh --children [--output json|human]
#   aspiration-plan-check.sh --leans [--output json|human]     what the open projects lean on
#
# Exit: 0 pass or not checked | 3 would block | 2 did not run (usage, error) | 1 a crash, never a verdict. Convention: core/config/conventions/aspirations.md.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
source "$HERE/_paths.sh"

case "${1:-}" in
    -h|--help) sed -n '2,8p' "$0"; exit 0 ;;
esac

# Hand python a native path (), as risk-lines.sh does.
_apc_py="$HERE/aspiration-plan-check.py"
if command -v cygpath >/dev/null 2>&1; then _apc_py="$(cygpath -m "$_apc_py")"; fi
python3 "$_apc_py" --world-dir "$WORLD_PATH" "$@"
