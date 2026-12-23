#!/usr/bin/env bash
# Build the handoff's critical_path from goal-selector.sh blocked (consolidation
# Step 9). Read-only. See handoff-critical-path.py for the cause rule and fields.
# Usage: handoff-critical-path.sh [--top N] [--blocked-file PATH]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/handoff-critical-path.py" "$@"
