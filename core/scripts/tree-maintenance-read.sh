#!/usr/bin/env bash
# Read the knowledge tree's maintenance log. Thin wrapper — see tree-maintenance-read.py for docs.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/tree-maintenance-read.py" "$@"
