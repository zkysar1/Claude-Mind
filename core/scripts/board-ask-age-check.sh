#!/usr/bin/env bash
# Age the asks addressed to local agents on the coordination board: surface the
# agent's own at 4 h, offer the rest for takeover at 8 h under a unit_claim lease,
# count (never alarm on) those past the 72 h triage window. See
# board-ask-age-check.py and board_ask_aging.py for the design. Bash-enforces
# precheck Phase 0.5b.2c (-d; sibling of handoff-aging-check.sh and
# inbox-alert-age-check.sh).
#
# Usage: board-ask-age-check.sh [--apply] [--agent NAME]
#   --apply  post the shared `ask-aged` digest (cooldown-guarded); default is a
#            report-only dry run.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
exec python3 "$CORE_ROOT/scripts/board-ask-age-check.py" "$@"
