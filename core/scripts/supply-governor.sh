#!/usr/bin/env bash
# supply-governor.sh — Phase 1 of /generate-domain-goals as arithmetic.
# Usage: supply-governor.sh --lanes asp-1,asp-2 --lane-floor N --high-water N
#                           --batch-cap N [--work-class C] [--exempt asp-3,...]
#                           [--source world|agent]
# See supply-governor.py for what it reads and the verdict it prints.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/supply-governor.py" "$@"
