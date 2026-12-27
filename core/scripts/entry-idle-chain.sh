#!/usr/bin/env bash
# entry-idle-chain.sh -- aspirations/SKILL.md Phases -0.5e.0 .. -0.5e' in one call:
# the quiescence cache, dry-idle cache and dry-spin guard checks, idle-tick.sh and
# quiescence-gate.py verify-wake, in that order, stopping at the first directive.
# Detail: core/scripts/entry-idle-chain.py.
#
#   MIND_AGENT=<agent> bash core/scripts/entry-idle-chain.sh [--digests] [--hold-verify-wake]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/entry-idle-chain.py" "$@"
