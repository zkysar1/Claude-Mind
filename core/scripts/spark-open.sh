#!/usr/bin/env bash
# spark-open.sh — aspirations-spark Step 0.5 and the Worker Spark Replay's open
# in one call.
#
# Usage: spark-open.sh <goal_id> [--boost] [--questions] [--manifest]
#
# Runs, in this order, each with its output passed through unchanged:
#   1. spark-fire-record.sh <goal_id>
#        stamps spark_fired_session, so Phase -0.5c.2 skips a second fire ()
#   2. spark-capture-batch.sh open --closing-goal <goal_id>
#        the replay's open: the batch file and the provenance diary row ()
# and prints `spark-open: fire-record rc N` between them, so the open's line and
# JSON come last.
#
# --boost (opt-in) also runs, between the two, boost-sparks-consume.sh --peek: a
# read of boost_generative_sparks that never clears it. It prints one line,
# `spark-open: boost: set` or `spark-open: boost: not set`, or, when the read
# fails or prints anything else, `spark-open: boost: not read (<reason>)`, never
# "not set". The Program-Alignment Response skips its consume call only on "not
# set"; the clear stays in that call, just before the handler. The peek's result
# never changes the exit code. Both take the goal this spark evaluates: spark-fire-dedup.py
# reads the record and the provenance row under that one goal id.
#
# --questions and --manifest (opt-in, each at most once, in any order after the
# goal id) run, after the peek and before the open, the two fixed reads the
# spark skill used to make by hand: `spark-questions-read.sh --active --brief`,
# printed as `spark-open: questions: <its JSON list>`, and
# `goal-retrieval-manifest.sh --goal-id <goal_id>`, printed as
# `spark-open: manifest: <its one JSON line>`. A read that cannot run, exits
# non-zero, prints nothing or prints something other than JSON of the expected
# kind prints `spark-open: <questions|manifest>: not read (rc N: <reason>)`,
# never an empty list, and the skill then makes its own call. Its stderr is
# passed through. Neither read changes the exit code.
#
# Bash, like spark-fire-record.sh: a python process must not spawn `bash wm-*.sh`
# (rb-225, rb-247).
#
# Exit codes, so neither failure hides behind the other:
#   0  both exited 0
#   N  the open's code when it is not 0 (2 slot unreadable, 3 provenance record
#      refused: spark-capture-batch.py); the record's code is on its line
#   4  the open exited 0 but the record did not; its line names the failing stage
#   9  not exactly one goal id, optionally followed by --boost, --questions and
#      --manifest, each at most once (missing, empty, a flag, several, a repeated
#      flag, or anything else after it): nothing run
# The record is fail-open: its failure never stops the open, and 4 is a code the
# open never returns.

set -euo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
cd "$PROJECT_ROOT"
source "$CORE_ROOT/scripts/_platform.sh"

BOOST=0
QUESTIONS=0
MANIFEST=0
bad=0
if [[ $# -lt 1 || -z "$1" || "$1" == -* ]]; then
    bad=1
else
    for arg in "${@:2}"; do
        case "$arg" in
            --boost) [[ "$BOOST" == "0" ]] && BOOST=1 || bad=1 ;;
            --questions) [[ "$QUESTIONS" == "0" ]] && QUESTIONS=1 || bad=1 ;;
            --manifest) [[ "$MANIFEST" == "0" ]] && MANIFEST=1 || bad=1 ;;
            *) bad=1 ;;
        esac
    done
fi
if [[ "$bad" == "1" ]]; then
    echo "spark-open: needs exactly one <goal_id>, optionally then --boost, --questions, --manifest (each once); nothing run" >&2
    echo "usage: spark-open.sh <goal_id> [--boost] [--questions] [--manifest]" >&2
    exit 9
fi
GOAL_ID="$1"

# read_section <label> <first char of a good answer> <command...>: one read, printed
# as `spark-open: <label>: <output>`, or `not read (rc N: <reason>)` when it failed,
# printed nothing, or printed something that is not the expected JSON. Never a
# confident empty answer from a read that did not happen.
read_section() {
    local label="$1" want="$2" out rc errf err="" why lead
    shift 2
    errf=$(mktemp 2>/dev/null) || errf=""
    out=$("$@" 2>"${errf:-/dev/null}")
    rc=$?
    if [[ -n "$errf" ]]; then
        err=$(cat "$errf" 2>/dev/null)
        rm -f "$errf"
    fi
    [[ -n "$err" ]] && printf '%s\n' "$err" >&2
    lead="${out#"${out%%[![:space:]]*}"}"
    if [[ "$rc" == "0" && "${lead:0:1}" == "$want" ]]; then
        echo "spark-open: $label: $lead"
        return
    fi
    if [[ "$rc" == "0" && -n "$lead" ]]; then
        why="not JSON: ${lead%%$'\n'*}"
    else
        why="${err##*$'\n'}"
        why="${why:-${out##*$'\n'}}"
        why="${why:-no output}"
    fi
    echo "spark-open: $label: not read (rc $rc: ${why:0:200})"
}

# set +e so no call can end the script before its rc is read.
set +e
bash "$CORE_ROOT/scripts/spark-fire-record.sh" "$GOAL_ID"
record_rc=$?
echo "spark-open: fire-record rc $record_rc"
if [[ "$BOOST" == "1" ]]; then
    boost_out=$(bash "$CORE_ROOT/scripts/boost-sparks-consume.sh" --peek 2>&1)
    boost_rc=$?
    case "$boost_rc:$boost_out" in
        "0:BOOST: set (not cleared)") echo "spark-open: boost: set" ;;
        "0:BOOST: not set") echo "spark-open: boost: not set" ;;
        *)
            why="${boost_out##*$'\n'}"
            why="${why:-no output}"
            echo "spark-open: boost: not read (rc $boost_rc: ${why:0:200})" ;;
    esac
fi
if [[ "$QUESTIONS" == "1" ]]; then
    read_section questions "[" bash "$CORE_ROOT/scripts/spark-questions-read.sh" --active --brief
fi
if [[ "$MANIFEST" == "1" ]]; then
    read_section manifest "{" bash "$CORE_ROOT/scripts/goal-retrieval-manifest.sh" --goal-id "$GOAL_ID"
fi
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
