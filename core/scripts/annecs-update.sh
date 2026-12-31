#!/usr/bin/env bash
# ANNECS counter update for /aspirations-evolve Step 6: read, add, set, log.
# See annecs-update.py. Usage: annecs-update.sh --created N --solved M [--source world|agent]
#   [--stamp-last-evolution] [--dry-run]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/annecs-update.py" "$@"
