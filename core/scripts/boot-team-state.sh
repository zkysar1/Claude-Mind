#!/usr/bin/env bash
# boot-team-state.sh: boot Step 1.7. Team-state summary, focus acknowledgement, first-boot
# init, and pending inbound handoffs (UNKNOWN, never zero, when status.sh fails).
# Usage: boot-team-state.sh [--json]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/boot-team-state.py" "$@"
