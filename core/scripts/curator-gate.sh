#!/usr/bin/env bash
# curator-gate.sh: score an insight through the curator quality gate; demote it on a fail.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/curator-gate.py" "$@"
