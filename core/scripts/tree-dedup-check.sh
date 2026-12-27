#!/usr/bin/env bash
# Say whether a new knowledge-tree node would repeat a sibling. Thin wrapper — see tree-dedup-check.py for docs.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/tree-dedup-check.py" "$@"
