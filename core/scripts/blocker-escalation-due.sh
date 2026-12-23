#!/usr/bin/env bash
# blocker-escalation-due -- which aged known_blockers are due a user escalation (aspirations-precheck
# Phase 0.5b.1): age vs proactive_escalation.blocker_age_hours, re-send cooldown vs re_escalation_hours,
# legacy id/created_at shapes normalized. Read-only; --record <id> appends the cooldown entry after the
# caller has notified. --resolve first runs Phase 0.5b's resolution pass (unblocking goal completed,
# component probe ok, no_probe expiry; probes and writes only with --apply). Detail: blocker-escalation-due.py.
#
#   bash core/scripts/blocker-escalation-due.sh [--json]
#   bash core/scripts/blocker-escalation-due.sh --json --resolve [--apply]
#   bash core/scripts/blocker-escalation-due.sh --record <blocker-id>
#
# Exit 0 = answered, 1 = a slot or the goal store could not be read (nothing resolved), or a write
# failed, 2 = usage.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/blocker-escalation-due.py" "$@"
