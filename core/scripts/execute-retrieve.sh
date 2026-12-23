#!/usr/bin/env bash
# execute-retrieve.sh: the fixed retrieval calls of every goal execution (node bump, supplementary retrieve, strategy match).
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/execute-retrieve.py" "$@"
