#!/usr/bin/env bash
# plateau-redirect-plan.sh — /aspirations-evolve Step 1.5's mechanical half: route each
# qualifying active aspiration by its learning trajectory (redirect / explore /
# diminishing); --apply archives and adds the investigation goals. --help.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/plateau-redirect-plan.py" "$@"
