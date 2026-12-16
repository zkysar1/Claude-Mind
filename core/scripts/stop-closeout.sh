#!/usr/bin/env bash
# The tidy-up a stop does by itself: thin wrapper around stop-closeout.py ().
# It never fails a stop: a wrapper that cannot start python prints why and exits 0.
set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# py -3 on Windows, python3 elsewhere: never a bare py -3 (guard-1098).
source "$SCRIPT_DIR/_python_launcher.sh"
PYLAUNCH="$(rt_python_launcher)" || PYLAUNCH=python3
if command -v cygpath >/dev/null 2>&1; then
    SCRIPT_DIR_NATIVE="$(cygpath -w "$SCRIPT_DIR")"
else
    SCRIPT_DIR_NATIVE="$SCRIPT_DIR"
fi
$PYLAUNCH "$SCRIPT_DIR_NATIVE/stop-closeout.py" "$@" || {
    rc=$?
    [ "$rc" -eq 2 ] && exit 2
    echo "stop-closeout: python exited $rc; nothing more was tidied" >&2
    exit 0
}
