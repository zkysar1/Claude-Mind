#!/usr/bin/env bash
# worker-park.sh: a worker Body's park sequence (park, post, give back, record, yank check) in one call.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/worker-park.py" "$@"
