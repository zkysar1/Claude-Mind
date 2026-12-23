#!/usr/bin/env bash
# The /curriculum-gates skill as a script: evaluate the gates, print them, and
# when every gate passed walk the guard-33 state machine over the
# self-escalation store (promote ONLY on a confirmed record; defer on
# awaiting_reply / denied / unreadable store / unwired transport; register a
# new confirmation request otherwise and return the notification for the
# model to send). See curriculum-gate-run.py for the contract.
# Usage: bash core/scripts/curriculum-gate-run.sh [--dry-run] [--lines]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/curriculum-gate-run.py" "$@"
