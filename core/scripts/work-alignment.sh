#!/usr/bin/env bash
# Measure how well the current work covers the agent's Self, as JSON (`check` is the default). Thin wrapper — see work-alignment.py for docs.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
CMD="${1:-check}"
shift 2>/dev/null || true
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/work-alignment.py" "$CMD" "$@"
