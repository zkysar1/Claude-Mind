#!/usr/bin/env bash
# Tree nodes named by the most-retrieved experiences (reconciliation priority
# for aspirations-execute Phase 4.5). See
# high-retrieval-nodes.py. Usage: high-retrieval-nodes.sh [--top N]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/high-retrieval-nodes.py" "$@"
