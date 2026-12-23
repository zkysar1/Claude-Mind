#!/usr/bin/env bash
# /prime Step 5.5b: the pending insight triggers, top 3 by severity, from a
# dry-run sweep. Read-only. See prime-pending-triggers.py.
# Usage: prime-pending-triggers.sh [--top N]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/prime-pending-triggers.py" "$@"
