#!/usr/bin/env bash
# Open Idea goals grouped by category for /aspirations-evolve Step 3.
# See idea-clusters.py. Usage: idea-clusters.sh [--threshold N] [--rows-file F]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/idea-clusters.py" "$@"
