#!/usr/bin/env bash
# Make /prime Phase 2's nine fixed calls (steps 4.5 to 11) in order and print each
# one's result as a block. See prime-phase2-reads.py.
# Usage: prime-phase2-reads.sh [--selftest]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/prime-phase2-reads.py" "$@"
