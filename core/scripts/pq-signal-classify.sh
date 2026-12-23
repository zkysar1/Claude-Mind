#!/usr/bin/env bash
# pq-signal-classify.sh — wrapper for pq-signal-classify.py (fresh-eyes-review Phase 2.3).
#
# Reads the pending questions and 30 days of the decisions board, applies the
# window, terminal-status and type/self.md tests, and prints pq_signals, the
# judge list and every rejected record with its reason as JSON on stdout.
# Exit 2 means --agent is missing, --since is not a duration, or a source was
# unreadable.
set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/pq-signal-classify.py" "$@"
