#!/usr/bin/env bash
# inbound-signal-sweep.sh — /aspirations-execute Phase 3.97's mechanical half: other agents'
# coordination posts (30m) and partner claims overlapping this goal, then the retrieval
# and diary line when any fired. Fail-open, exit 0. --help.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/inbound-signal-sweep.py" "$@"
