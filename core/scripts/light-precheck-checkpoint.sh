#!/usr/bin/env bash
# light-precheck-checkpoint.sh — blocked-sleep light-precheck (Phase -0.5e,
# Branch B): resume, stay quiet, wait, or send a "still blocked" notice,
# with the slot writes each takes; `sent` records the notice; `wake` classifies
# a Branch B wake and `clear` nulls the three sleep slots.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/light-precheck-checkpoint.py" "$@"
