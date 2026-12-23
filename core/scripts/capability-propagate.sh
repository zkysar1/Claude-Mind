#!/usr/bin/env bash
# capability-propagate.sh: propagate a node up the tree (tree-propagate.sh) and log each capability rise.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/capability-propagate.py" "$@"
