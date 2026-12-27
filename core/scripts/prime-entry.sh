#!/usr/bin/env bash
# Make /prime Phase 0.5's state read, path validator and lane-pin review calls
# and print each one's result. See prime-entry.py.
# Usage: prime-entry.sh
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/prime-entry.py" "$@"
