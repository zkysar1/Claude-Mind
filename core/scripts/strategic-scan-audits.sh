#!/usr/bin/env bash
# strategic-scan-audits.sh — aspirations-strategic-scan Phases S4.5 and S4.6 in
# one call: runs silent-gap-audit.py and skill-evaluate.py reconsolidation, each
# with the phase's own arguments (both --apply, so both file as before), and
# prints each audit's output verbatim under its own header; an audit that fails,
# times out or cannot start is headed NOT RUN. Always exits 0 (fail-open); 2 on
# bad arguments. The skill calls the .py directly (rb-225/rb-247). Dispatches to
# strategic-scan-audits.py; see its docstring.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/strategic-scan-audits.py" "$@"
