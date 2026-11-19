#!/usr/bin/env bash
# Is anything running on this box? Thin wrapper around box_busy.py ().
#
# Usage:
#   bash core/scripts/box-busy.sh [--host <box>] [--local-only] [--agents-root <dir>] [--json]
#
# The BOX question has its own probe because `agent-state` (session-state-get.sh)
# answers a different one: it is REDUCER-owned, and a worker Body never writes it,
# so a box whose only Body is a worker reads IDLE while that worker loops flat out
# (guard-5821). This reads what every Body DOES write: the heartbeat carrier
# (store of record; plus this checkout when the box is this one) and the local
# per-session tick.
#
# Stdout: a Body table, or JSON with --json. Exit codes (0 means "yes, something
# is running", so `if bash core/scripts/box-busy.sh; then` reads correctly):
#   0  BUSY       >= 1 live Body seen
#   1  NONE_SEEN  a readable scan saw none -- a FLOOR, never "idle"
#   2  UNKNOWN    a read could not rule a Body out
# A caller that gates a destructive step must refuse on 0 AND 2.
#
# A gate on ONE tree passes --local-only (no store read: it saves seconds and does not depend on
# the store being up; only this checkout's Bodies are seen, and a NONE_SEEN says so in a caveat),
# or --agents-root <dir> for another tree on this box (implies --local-only; a directory that does
# not exist is UNKNOWN). There is no environment variable for the root: pass the flag ().
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# py -3 on Windows, python3 elsewhere: never a bare `py -3` (, guard-1098).
source "$SCRIPT_DIR/_python_launcher.sh"
PYLAUNCH="$(rt_python_launcher)" || PYLAUNCH=python3
# An exit code is a verdict only when the verdict was printed. Python exits 1 on an uncaught
# exception, and an import failure happens before the engine's own handler exists; 1 is NONE_SEEN,
# so without this a crash would read as "nothing seen". Stdout is captured so a real verdict
# passes through unchanged and a silent exit 1 becomes UNKNOWN (stderr is never captured).
rc=0
out="$($PYLAUNCH "$SCRIPT_DIR/box_busy.py" "$@")" || rc=$?
if [ -n "$out" ]; then printf '%s\n' "$out"; fi
if [ "$rc" -eq 1 ] && [[ "$out" != *NONE_SEEN* ]]; then
    echo "box-busy: the engine exited 1 without printing a NONE_SEEN verdict (it crashed); reporting UNKNOWN" >&2
    rc=2
fi
exit "$rc"
