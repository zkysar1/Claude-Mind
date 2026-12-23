#!/usr/bin/env bash
# spark-fire-record.sh — record one spark firing for the pending_phase_6_spark
# sentinel dedup (). aspirations-spark Step 0.5 calls it through spark-open.sh.
#
# Usage: spark-fire-record.sh <goal_id>
#
# Both fire paths of aspirations-spark reach Step 0.5: the in-turn fast path
# (recurring-close.sh's stdout imperative) and the sentinel, which
# aspirations/SKILL.md Phase -0.5c.2 consumes on the next iteration. With no
# shared record the fast path fires twice for one goal. This stamps the goal in
# the wm slot spark_fired_session, so that check skips the second fire.
#
# The record is the three-stage pipeline the skill used to type by hand:
#   wm-read.sh spark_fired_session --json | spark-fire-dedup.py record <goal_id> | wm-set.sh spark_fired_session
# Bash runs both wm wrappers; python only reads stdin and writes stdout. A
# python process must not spawn `bash wm-*.sh` itself: that hangs (rb-225,
# rb-247). spark-fire-dedup.py's docstring has the rest.
#
# Writes exactly what the typed pipeline wrote, in the same order. A failed
# wm-read still writes: the helper reads empty stdin as an empty map, so the
# slot then holds only this goal (test_cli_record_handles_null_stdin). The exit
# code is wm-set's, as the typed pipeline's was. The only addition is one line
# naming the outcome, and each failing stage with its exit code.
#
# Fail-open for the caller: a record error must never block the spark.
# Exit 2 (nothing read or written) when the goal id is missing, a flag, or one
# of several arguments.

set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"

if [[ $# -ne 1 || -z "$1" || "$1" == -* ]]; then
    echo "spark-fire-record: needs exactly one <goal_id>; nothing recorded" >&2
    echo "usage: spark-fire-record.sh <goal_id>" >&2
    exit 2
fi
GOAL_ID="$1"

# set +e so a failing stage cannot end the script before PIPESTATUS is read.
set +e
bash "$CORE_ROOT/scripts/wm-read.sh" spark_fired_session --json \
    | python3 "$CORE_ROOT/scripts/spark-fire-dedup.py" record "$GOAL_ID" \
    | bash "$CORE_ROOT/scripts/wm-set.sh" spark_fired_session
rcs=("${PIPESTATUS[@]}")
set -e

stages="wm-read=${rcs[0]} record=${rcs[1]} wm-set=${rcs[2]}"
if [[ "${rcs[2]}" != "0" ]]; then
    echo "spark-fire-record: $GOAL_ID not recorded: $stages" >&2
elif [[ "${rcs[0]}" != "0" || "${rcs[1]}" != "0" ]]; then
    echo "spark-fire-record: $GOAL_ID recorded, but an earlier stage failed: $stages" >&2
else
    echo "spark-fire-record: $GOAL_ID recorded"
fi
exit "${rcs[2]}"
