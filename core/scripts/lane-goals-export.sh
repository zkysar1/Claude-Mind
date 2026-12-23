#!/usr/bin/env bash
# Export the open goals of named aspiration lanes, one asp|goal-id|status|priority|title
# line each: /generate-domain-goals' dedup corpus. See lane-goals-export.py.
# Usage: lane-goals-export.sh --lanes asp-1,asp-2 [--source world|agent] [--out FILE]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/lane-goals-export.py" "$@"
