#!/usr/bin/env bash
# skill-gap-forge-ratchet.sh — advisory drift check with baseline ratchet for forge claims
# (phantom forges and dangling gap_refs, ). Wired into /verify-learning.
# Exit 0 always unless VERIFY_LEARNING_DRIFT_HARD_GATE=1.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/skill-gap-forge-ratchet.py" "$@"
