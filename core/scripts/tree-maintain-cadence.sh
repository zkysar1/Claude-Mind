#!/usr/bin/env bash
# tree-maintain-cadence -- loop digest Phase 8.8: is /tree maintain due?
# rc 0 fire (args says --backlog or not), 1 not due, 2 an input was unreadable.
#   bash core/scripts/tree-maintain-cadence.sh
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/tree-maintain-cadence.py" "$@"
