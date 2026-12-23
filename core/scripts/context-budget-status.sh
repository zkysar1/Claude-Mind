#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
set -euo pipefail
# : Claude Code cancels an overrunning status line with `taskkill /T /F`. The console host dies first,
# the shell then starts a cygwin-console-helper for its next program, and is killed before releasing it: an orphan.
# So on Windows exec the native interpreter at once (4 processes, not 20); the script needs no shell setup.
if [ -x /c/Windows/py ]; then
    s="${0//\\//}"; d="${s%/*}"; [ "$d" != "$s" ] || d=.
    # $0 may use backslashes; a native program needs a drive-form path even under MSYS_NO_PATHCONV=1 (guard-161, rb-102161).
    case "$d" in /[A-Za-z]/*) d="${d:1:1}:${d:2}" ;; esac
    exec /c/Windows/py -3 "$d/context-budget-status.py" "$@"
fi
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
source "$CORE_ROOT/scripts/_platform.sh"
exec python3 "$CORE_ROOT/scripts/context-budget-status.py" "$@"
