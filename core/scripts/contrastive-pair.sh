#!/usr/bin/env bash
# contrastive-pair.sh — hypothesis reflection Step 2.6: the CONFIRMED/CORRECTED
# pair in a category over both pipeline stages, and whether the reasoning bank
# already holds it. Read-only. See the .py docstring.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/contrastive-pair.py" "$@"
