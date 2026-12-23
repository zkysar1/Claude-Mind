#!/usr/bin/env bash
# Partner beliefs about this agent, weighted and answer-checked, for
# /fresh-eyes-review Phase 2.6b. See partner-beliefs.py.
# Usage: partner-beliefs.sh [--since 60d]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/partner-beliefs.py" "$@"
