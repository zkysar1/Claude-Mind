#!/usr/bin/env bash
# experience-gate.sh: learning-gate Phase 9.5-exp. Ask the experience store for the goal's
# record; on a miss, write the recovery .md and record. Prints one JSON verdict.
# Usage: experience-gate.sh --goal G --title T --category C --summary S [--outcome-class deep|routine]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/experience-gate.py" "$@"
