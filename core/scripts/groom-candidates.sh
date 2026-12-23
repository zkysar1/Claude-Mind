#!/usr/bin/env bash
# groom-candidates.sh — aspiration grooming's mechanical half: scan (Step 1 predicates 1a-1e and
# the ownership verdict) or apply (Step 3 writes behind a live re-check, the tally). --help.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/groom-candidates.py" "$@"
