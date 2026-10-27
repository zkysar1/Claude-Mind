#!/usr/bin/env bash
# domain-leak-hostname-ratchet.sh — advisory ratchet over box hostnames in the seed.
# Counts the hit lines of the box-hostname patterns that domain-leak-check.sh
# --hostnames-only finds in the files the seed ships: the count may shrink and never
# grow. A run the gate cannot vouch for leaves the baseline UNTOUCHED (vacuous-run
# guard) rather than seeding a low value.
# Exit 0 always unless VERIFY_LEARNING_DRIFT_HARD_GATE=1.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/domain-leak-hostname-ratchet.py" "$@"
