#!/usr/bin/env bash
# session-telemetry.sh -- the /start and /stop session-telemetry writes (open, close, crash)
# as one command over the pure library _session_telemetry.py. No daemon call:
# it must work with the daemon dead. Usage and output: core/scripts/session-telemetry.py.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/session-telemetry.py" "$@"
