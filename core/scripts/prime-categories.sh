#!/usr/bin/env bash
# prime-categories.sh — the categories /prime Phase 3 loads, tiered and capped
# from the profile focus, the full aspirations compact and active hypotheses.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/prime-categories.py" "$@"
