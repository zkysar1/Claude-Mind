#!/usr/bin/env bash
# Park an uncommitted change that must not land: save it as a patch in the world, then put the files back.
# Usage: park-change.sh <goal-id> <file>...     (header of park_change.py has the why and the order)
set -euo pipefail
CORE_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=/dev/null
source "$CORE_ROOT/scripts/_paths.sh"
exec python3 "$CORE_ROOT/scripts/park_change.py" "$@"
