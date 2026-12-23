#!/usr/bin/env bash
# negation-sweep.sh: run every exhaustive-search surface in one read-only call before a negative claim.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/negation-sweep.py" "$@"
