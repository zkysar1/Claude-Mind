#!/usr/bin/env bash
# seed-purity-gate.sh — thin wrapper for seed-purity-gate.py: a plant may not leave MORE domain
# vocabulary in the destination than the destination's HEAD already holds.
#
# Usage:
#   bash core/scripts/seed-purity-gate.sh TREE [--source ROOT] [--baseline REV]
#   bash core/scripts/seed-purity-gate.sh --gate TREE [--source ROOT] [--baseline REV]
#
# --baseline REV compares with that commit instead of TREE's HEAD (promote --pr passes the
# commit its PR branch forked from). A REV that names no commit is COULD-NOT-RUN.
#
# Plain mode passes the gate's own exit code through:
#   0 PASS | 3 BLOCKED | 4 COULD-NOT-RUN | 2 usage
#
# --gate mode is for the plant pipeline (seed-transplant.sh, promote-to-upstream.sh).
# It maps the gate's code onto the pipeline's exit vocabulary, in ONE place:
#   0  -> 0   no domain term grew, proceed
#   3  -> 14  BLOCKED: the plant would add domain vocabulary to the seed
#   *  -> 15  COULD-NOT-RUN, for EVERY other code (4, a usage error, a Python crash that
#             exits 1, a missing interpreter). Only 0 is a pass and only 3 is a verdict.
set -u
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# py -3 on Windows, python3 elsewhere: never a bare `py -3`.
source "$SCRIPT_DIR/_python_launcher.sh" 2>/dev/null
PYLAUNCH=""
rt_python_launcher_into PYLAUNCH 2>/dev/null || PYLAUNCH=python3
[ -n "$PYLAUNCH" ] || PYLAUNCH=python3

GATE=0
ARGS=()
for a in "$@"; do
    if [ "$a" = "--gate" ]; then GATE=1; else ARGS+=("$a"); fi
done

if [ $GATE -eq 0 ]; then
    exec $PYLAUNCH "$SCRIPT_DIR/seed-purity-gate.py" ${ARGS[@]+"${ARGS[@]}"}
fi

$PYLAUNCH "$SCRIPT_DIR/seed-purity-gate.py" ${ARGS[@]+"${ARGS[@]}"}
rc=$?
case $rc in
    0)  exit 0 ;;
    3)  echo "[seed-purity-gate] gate: BLOCKED (exit 14)" >&2; exit 14 ;;
    *)  echo "[seed-purity-gate] gate: COULD NOT RUN (gate rc=$rc) -> exit 15; a verdict that cannot be read is not a pass" >&2; exit 15 ;;
esac
