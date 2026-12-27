#!/usr/bin/env bash
# spark-open.sh — aspirations-spark Step 0.5 and the Worker Spark Replay's open
# in one call.
#
# Usage: spark-open.sh <goal_id>
#
# Runs, in this order, each with its output passed through unchanged:
#   1. spark-fire-record.sh <goal_id>
#        stamps spark_fired_session, so Phase -0.5c.2 skips a second fire ()
#   2. spark-capture-batch.sh open --closing-goal <goal_id>
#        the replay's open: the batch file and the provenance diary row ()
# and prints `spark-open: fire-record rc N` between them, so the open's line and
# JSON come last. Both take the goal this spark evaluates: spark-fire-dedup.py
# reads the record and the provenance row under that one goal id.
#
# Bash, like spark-fire-record.sh: a python process must not spawn `bash wm-*.sh`
# (rb-225, rb-247).
#
# Exit codes, so neither failure hides behind the other:
#   0  both exited 0
#   N  the open's code when it is not 0 (2 slot unreadable, 3 provenance record
#      refused: spark-capture-batch.py); the record's code is on its line
#   4  the open exited 0 but the record did not; its line names the failing stage
#   9  not exactly one goal id (missing, empty, a flag, or several): nothing run
# The record is fail-open: its failure never stops the open, and 4 is a code the
# open never returns.

set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"

if [[ $# -ne 1 || -z "$1" || "$1" == -* ]]; then
    echo "spark-open: needs exactly one <goal_id>; nothing run" >&2
    echo "usage: spark-open.sh <goal_id>" >&2
    exit 9
fi
GOAL_ID="$1"

# set +e so neither call can end the script before its rc is read.
set +e
bash "$CORE_ROOT/scripts/spark-fire-record.sh" "$GOAL_ID"
record_rc=$?
echo "spark-open: fire-record rc $record_rc"
bash "$CORE_ROOT/scripts/spark-capture-batch.sh" open --closing-goal "$GOAL_ID"
open_rc=$?
set -e

if [[ "$open_rc" != "0" ]]; then
    exit "$open_rc"
fi
if [[ "$record_rc" != "0" ]]; then
    exit 4
fi
exit 0
