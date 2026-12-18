#!/usr/bin/env bash
# knowledge-model-ratchet.sh — baseline ratchet for the code sites the knowledge-model plan
# retires (). Run by the verify-learning check that names it, and by hand; --dry-run reports
# without writing.
# Exit 0 always unless VERIFY_LEARNING_DRIFT_HARD_GATE=1; 2 when it could not read or write.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/knowledge-model-ratchet.py" "$@"
