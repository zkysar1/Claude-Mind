#!/usr/bin/env bash
# domain-leak-marker-ratchet.sh — advisory ratchet over the domain-leak-exempt marker.
# Counts the tracked framework files that claim the exemption (
# outcome 1): the count may shrink and never grow. A census that cannot read its
# population leaves the baseline UNTOUCHED (vacuous-run guard) rather than
# seeding a low value.
# Exit 0 always unless VERIFY_LEARNING_DRIFT_HARD_GATE=1.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/domain-leak-marker-ratchet.py" "$@"
