#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# partner-snapshot.sh — aspirations-precheck Phase 0-pre.0 partner lines;
# --detail [--completions N] for the fresh-eyes partner reads.
#
# Reads `team-state-read.sh --json` on stdin and prints the partner and
# inbox-backlog lines. Dispatches to partner-snapshot.py; see its docstring.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/partner-snapshot.py" "$@"
