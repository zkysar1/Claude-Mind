#!/usr/bin/env bash
# Full-cycle reflection obligation verdict (skip | defer | fire) for
# /aspirations-learning-gate Phase 9.8. See reflection-obligation.py.
# Usage: reflection-obligation.sh --productive N [--board-file F]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/reflection-obligation.py" "$@"
