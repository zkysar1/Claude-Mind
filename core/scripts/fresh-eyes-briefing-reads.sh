#!/usr/bin/env bash
# The five fixed reads of /fresh-eyes-review Phase 2.4-2.6b in one call, each
# printed verbatim with its own exit code (with --from 2.2, the eleven of
# Phase 2.2-2.6b; with --program, /fresh-eyes-program's 2.3, 2.4 and 2.6b).
# See fresh-eyes-briefing-reads.py.
# Usage: fresh-eyes-briefing-reads.sh [--from 2.2 [--conventions] | --program]
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/fresh-eyes-briefing-reads.py" "$@"
