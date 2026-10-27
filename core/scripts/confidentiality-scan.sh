#!/usr/bin/env bash
# confidentiality-scan.sh — thin wrapper for confidentiality-scan.py ().
#
# Usage:
#   bash core/scripts/confidentiality-scan.sh TREE [--source ROOT] [--verdict-out F] [--pr-body-out F]
#   bash core/scripts/confidentiality-scan.sh --gate TREE [same flags]
#
# Plain mode passes the scanner's own exit code through:
#   0 CLEAN | 3 BLOCKED | 4 COULD-NOT-RUN | 2 usage
#
# --gate mode is for the plant pipeline (seed-transplant.sh, promote-to-upstream.sh).
# It maps the scanner's code onto the pipeline's exit vocabulary, in ONE place:
#   0  -> 0   clean, proceed
#   3  -> 12  BLOCKED: private data found in the planted tree
#   *  -> 13  COULD-NOT-RUN, for EVERY other code (4, a usage error, a Python crash
#             that exits 1, a missing interpreter). Only 0 is a pass and only 3 is
#             a verdict; guard-5430 / rb-11699: a gate that maps "not 3" to a pass
#             publishes on the day it breaks.
set -u
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# py -3 on Windows, python3 elsewhere: never a bare `py -3` (guard-1098).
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
    exec $PYLAUNCH "$SCRIPT_DIR/confidentiality-scan.py" ${ARGS[@]+"${ARGS[@]}"}
fi

$PYLAUNCH "$SCRIPT_DIR/confidentiality-scan.py" ${ARGS[@]+"${ARGS[@]}"}
rc=$?
case $rc in
    0)  exit 0 ;;
    3)  echo "[confidentiality-scan] gate: BLOCKED (exit 12)" >&2; exit 12 ;;
    *)  echo "[confidentiality-scan] gate: COULD NOT RUN (scanner rc=$rc) -> exit 13; a verdict that cannot be read is not a pass" >&2; exit 13 ;;
esac
