#!/usr/bin/env bash
# aspiration-cap-plan.sh: plan the max_active aspiration cap; --apply retires/completes per the plan.
# Usage: aspiration-cap-plan.sh [--incoming N] [--source world|agent] [--apply]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/aspiration-cap-plan.py" "$@"
