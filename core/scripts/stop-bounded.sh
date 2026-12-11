#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- session-state critical path of the graceful stop. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# stop-bounded.sh -- a host-ended run that compacted mid-stop finishes without consolidating ().
# Usage: stop-bounded.sh check|handoff. Why and the two facts it needs: stop_bounded.py.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/stop_bounded.py" "$@"
