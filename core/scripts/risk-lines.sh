#!/usr/bin/env bash
# risk-lines.sh -- the program risk list (world/knowledge/tree/system/program-risks.md): readings, answers, upkeep.
#
#   risk-lines.sh status [--json]       every line's state and the verdict: refocus | look | hold
#   risk-lines.sh tick [--dry-run]      what the tick job runs: due readings, changed states, answers to file
#   risk-lines.sh read <line> [--holds yes|no] [--note TEXT]
#   risk-lines.sh answer [--dry-run]    file the answer of every line in trouble that has none open
#   risk-lines.sh miss --what TEXT --seen-by owner|customer|other
#   risk-lines.sh miss --settle ID (--line rl-x | --because TEXT)
#   risk-lines.sh derived [--dry-run]   stamp the list as checked against the Program as it stands
#   risk-lines.sh ensure [--dry-run]    create the list, with its seed lines, in a world that has none
#   risk-lines.sh measure NAME          one whole number for a seed line
#
# Convention: core/config/conventions/risk-lines.md.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
source "$HERE/_paths.sh"

case "${1:-}" in
    -h|--help|"") sed -n '2,15p' "$0"; exit 0 ;;
esac

# Hand python a native path (), as liveness-check.sh does.
_rl_py="$HERE/risk-lines.py"
if command -v cygpath >/dev/null 2>&1; then _rl_py="$(cygpath -m "$_rl_py")"; fi
python3 "$_rl_py" --world-dir "$WORLD_PATH" "$@"
