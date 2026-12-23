#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# boredom-surface.sh — aspirations-precheck Phase 0-pre.0b one-liner.
#
# Reads `wm-read.sh loop_state --json` on stdin and prints the routine-drift
# line, or nothing. Dispatches to boredom-surface.py; see its docstring.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/boredom-surface.py" "$@"
