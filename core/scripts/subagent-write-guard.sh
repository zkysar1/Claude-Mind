#!/usr/bin/env bash
# subagent-write-guard -- thin bash entry for the shared Mind-store write guard
# ( OUTCOME 3). The logic lives in subagent-write-guard.py; this
# wrapper only resolves python and passes the caller name through, so a
# writer wrapper's call site stays one line and platform-agnostic
# (no-transcription contract, guard-2676 -- NO copies of the logic here).
#
# Usage (right after PROJECT_ROOT is resolved in a writer wrapper):
#   if ! bash "$CORE_ROOT/scripts/subagent-write-guard.sh" "$0"; then
#       exit 3
#   fi
#
# Exit codes (the .py owns them; this wrapper propagates them verbatim):
#   0  -- allowed (marked parent, executor subagent, non-harness daemon,
#          or an audited override)
#   3  -- REFUSED: a researcher (or unmarked, default-researcher) subagent
#          context reached a guarded writer. The refusal message on stderr
#          names the role rule.
#
# The .py FAILS OPEN: any internal error allows the call (with a stderr
# warning + an audit line). A guard that can wedge the fleet's writers is
# worse than no guard.
set -uo pipefail

# Every guarded write runs this file in a fresh bash, so the usual route makes
# no fork: on Git Bash a $( ) costs 15-20 ms and a dirname or cygpath launch
# 50-75 ms, several times that on a loaded box. Callers pass an absolute,
# /-separated path ("$CORE_ROOT/scripts/..."), whose directory is ${0%/*}; any
# other spelling takes cd/dirname/pwd as before.
case "$0" in
    /*/*) _SELF_DIR="${0%/*}" ;;
    *) _SELF_DIR="$(cd "$(dirname "$0")" && pwd)" ;;
esac
GUARD_PY="$_SELF_DIR/subagent-write-guard.py"
# guard-161: pwd gives a /c/... path. A caller that sourced _platform.sh exports
# MSYS_NO_PATHCONV=1, so a native Windows python reads it as C:\c\..., exits 2,
# and every guarded writer refuses. Hand python the C:/... form, as _platform.sh
# does for the roots; cygpath exists only under MSYS (rb-2650). A /x/... drive
# path becomes X:/..., which is what cygpath -m prints for it; any other path
# still goes through cygpath.
if [ -n "${MSYSTEM:-}" ]; then
    case "$GUARD_PY" in
        /[a-zA-Z]/*) _drive="${GUARD_PY:1:1}"; GUARD_PY="${_drive^}:${GUARD_PY:2}" ;;
        *) if command -v cygpath >/dev/null 2>&1; then GUARD_PY="$(cygpath -m "$GUARD_PY")"; fi ;;
    esac
fi
CALLER="${1:-<unknown>}"

# The repo's launcher idiom (test_no_bare_py3_in_scripts, ): `py -3` on a
# Windows-native shell, `python3` elsewhere. A missing helper falls back to python3,
# so a sandbox copy of this script still resolves an interpreter.
# shellcheck source=/dev/null
source "$_SELF_DIR/_python_launcher.sh" 2>/dev/null || true
rt_python_launcher_into PYLAUNCH 2>/dev/null || PYLAUNCH=python3
if command -v "${PYLAUNCH%% *}" >/dev/null 2>&1; then
    # shellcheck disable=SC2086
    exec $PYLAUNCH "$GUARD_PY" "$CALLER"
else
    # No python at all: the guard cannot identify. Fail OPEN (a writer that
    # cannot run python cannot run the daemon path either, but a bare
    # failure here would turn "no python" into "writer wedged" for shell
    # fallback paths that still work).
    echo "[subagent-write-guard] no python interpreter found; failing OPEN (call allowed)." >&2
    exit 0
fi
