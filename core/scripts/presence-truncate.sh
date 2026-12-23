#!/usr/bin/env bash
# presence-truncate.sh: keep the last N entries of every world/presence/<agent>.jsonl.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/presence-truncate.py" "$@"
