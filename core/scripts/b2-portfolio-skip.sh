#!/usr/bin/env bash
# B2 "portfolio unchanged" skip for /aspirations-all-blocked: check whether
# the last empty generation ran against the same completed-goal count, and
# mark the count after an empty generation. See b2-portfolio-skip.py.
# Usage: b2-portfolio-skip.sh check | mark-empty [--completed N]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/b2-portfolio-skip.py" "$@"
