#!/usr/bin/env bash
# Print the learning arc of one or more aspirations as JSON. Thin wrapper — see aspiration-trajectory.py for docs.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/aspiration-trajectory.py" "$@"
