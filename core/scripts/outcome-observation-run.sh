#!/usr/bin/env bash
# core/scripts/outcome-observation-run.sh
#
# Wrapper for world/scripts/outcome-metrics-collect.sh. Resolves the script
# via $WORLD_DIR absolute path (the previous Step 8.12 invocation used the
# relative form `bash world/scripts/...` which fails because `world/` is a
# virtual prefix mapping to an external user-supplied path — see
# .claude/rules/path-resolution.md). That relative-path bug caused the
# 2026-04-24 to 2026-05-14 silent staleness window.
#
# Three responsibilities:
#   1. Resolve the collector via $WORLD_DIR — restores the cadence wiring.
#   2. Append an audit entry to core/logs/outcome-observation-runs.jsonl
#      (replaces the original `2>/dev/null || true` silent-swallow).
#   3. Return exit 0 unconditionally — fail-open at wrapper level so
#      state-update never aborts on collector errors.
#
# Usage:
#   outcome-observation-run.sh [--if-stale-hours N | --skip-if-audited] <goal_id> <outcome_class>
# Optional gate, at most one, before the two positionals. It prints one line
# saying whether it ran or skipped and why; a skip appends nothing. Each one is
# the shell test its caller used to type by hand, kept decision for decision:
#   --if-stale-hours N  run when the log is not a regular file or its age
#                       ((now - stat mtime) / 3600, bash integer division) is
#                       >= N; a mtime that stat cannot read skips, as the typed test's
#                       broken arithmetic did. (aspirations-state-update Step 4.5)
#   --skip-if-audited   skip when the log's last line (tail -1) matches the
#                       regex "goal_id": *"<goal_id>"; an absent or unreadable
#                       log runs. (state-update-audit-digest Step 8.12)
# A bad gate argument prints usage and exits 2 before anything runs.
# Called from:
#   - world/conventions/outcome-observation.md Step 1 (deep-outcome path)
#   - aspirations-state-update Step 4.5 (opportunistic refresh for
#     routine outcomes when the invocation log is 24h old)

set -u
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/_paths.sh"
# Windows-form paths for the python3 open() below (; guard-115,
# guard-2251). OBS_LOG reaches python only as an env var, and MSYS stops
# translating /c/... values for native programs once a caller has exported
# MSYS_NO_PATHCONV=1 -- iteration-close.sh has, so the audit line was lost on
# every Windows close. normalize_msys_path on the python side would not do: it
# converts only paths that already exist, and the first write creates this file.
source "$SCRIPT_DIR/_platform.sh"

GATE=""
STALE_HOURS=""
USAGE="usage: outcome-observation-run.sh [--if-stale-hours N | --skip-if-audited] <goal_id> <outcome_class>"
case "${1:-}" in
    --if-stale-hours)
        GATE=stale
        STALE_HOURS="${2:-}"
        case "$STALE_HOURS" in
            ''|*[!0-9]*) echo "[outcome-observation-run] --if-stale-hours needs a whole number of hours. $USAGE" >&2; exit 2 ;;
        esac
        shift 2 ;;
    --skip-if-audited)
        GATE=audited
        shift ;;
esac
case "${1:-}" in
    --if-stale-hours|--skip-if-audited) echo "[outcome-observation-run] one gate per call. $USAGE" >&2; exit 2 ;;
esac

GOAL_ID="${1:-unknown}"
OUTCOME_CLASS="${2:-unknown}"
AGENT="${MIND_AGENT:-unknown}"
LOG_FILE="$PROJECT_ROOT/core/logs/outcome-observation-runs.jsonl"
COLLECTOR="$WORLD_DIR/scripts/outcome-metrics-collect.sh"
METRICS_FILE="$WORLD_DIR/outcome-metrics.yaml"

# The gates. stderr from stat and tail is left to show, as it did when callers
# typed these tests themselves.
if [ "$GATE" = stale ]; then
    if [ ! -f "$LOG_FILE" ]; then
        echo "[outcome-observation-run] running: no log file at $LOG_FILE"
    else
        LOG_MTIME=$(stat -c %Y "$LOG_FILE")
        STAT_RC=$?
        NOW=$(date +%s)
        # A non-number here broke the typed test's $(( )), and its `if` skipped.
        if ! [[ "$LOG_MTIME" =~ ^-?[0-9]+$ && "$NOW" =~ ^-?[0-9]+$ ]]; then
            echo "[outcome-observation-run] skipped: log age unreadable (stat rc=$STAT_RC gave '$LOG_MTIME', date gave '$NOW'), as the typed test skipped"
            exit 0
        fi
        AGE_H=$(( ( NOW - LOG_MTIME ) / 3600 ))
        if [ "$AGE_H" -ge "$STALE_HOURS" ]; then
            echo "[outcome-observation-run] running: last run ${AGE_H}h ago (>= ${STALE_HOURS}h)"
        else
            echo "[outcome-observation-run] skipped: last run ${AGE_H}h ago (< ${STALE_HOURS}h)"
            exit 0
        fi
    fi
elif [ "$GATE" = audited ]; then
    if [ ! -f "$LOG_FILE" ]; then
        echo "[outcome-observation-run] running: no log file at $LOG_FILE"
    else
        # The goal id goes into the regex raw, exactly as the typed test did.
        tail -1 "$LOG_FILE" | grep -q "\"goal_id\": *\"$GOAL_ID\""
        GATE_RCS=("${PIPESTATUS[@]}")
        if [ "${GATE_RCS[1]}" -eq 0 ]; then
            echo "[outcome-observation-run] skipped: already audited for $GOAL_ID (the log's last line names it)"
            exit 0
        elif [ "${GATE_RCS[0]}" -ne 0 ]; then
            echo "[outcome-observation-run] running: could not read the log's last line (tail rc=${GATE_RCS[0]})"
        else
            echo "[outcome-observation-run] running: the log's last line does not name $GOAL_ID"
        fi
    fi
fi

mkdir -p "$(dirname "$LOG_FILE")"
START_TS=$(date +%Y-%m-%dT%H:%M:%S)

if [ ! -f "$COLLECTOR" ]; then
    EXIT=127
    STDERR_HEAD="collector script not found at $COLLECTOR"
    METRICS_MTIME="absent-collector"
else
    STDERR_TMP=$(mktemp)
    bash "$COLLECTOR" 2>"$STDERR_TMP" >/dev/null
    EXIT=$?
    STDERR_HEAD=$(head -1 "$STDERR_TMP" | tr -d '\n\r' | cut -c1-200)
    rm -f "$STDERR_TMP"
    if [ -f "$METRICS_FILE" ]; then
        METRICS_MTIME=$(stat -c %y "$METRICS_FILE" | cut -d'.' -f1)
    else
        METRICS_MTIME="absent"
    fi
fi

# Operator-visible warning on failure (). The audit
# entry below records exit + stderr_head, but a FILE is not the same visibility
# as a line in the loop's captured output. iteration-close.sh previously called
# the collector directly and warned on failure; routing it through this wrapper
# would have SILENTLY dropped that warning, because this wrapper exits 0 by
# contract. Emitting it here preserves the warning for that caller and adds it
# for every other one, without touching the exit-0 contract state-update depends
# on. Trading a visible warning for a structured log entry would have been a
# quiet downgrade of exactly the signal this wrapper exists to provide.
if [ "$EXIT" -ne 0 ]; then
    echo "[outcome-observation-run] WARN: collector failed rc=$EXIT (non-fatal;" \
         "outcome-metrics.yaml not advanced). stderr: ${STDERR_HEAD:-<none>}" >&2
fi

# Values passed via env (guard-165: never interpolate bash vars into Python source).
# Single python3 invocation per python-invocation.md rule 3: inside a .sh wrapper
# that has sourced _paths.sh, the shim is on PATH and python3 is canonical.
OBS_TS="$START_TS" \
OBS_AGENT="$AGENT" \
OBS_GOAL="$GOAL_ID" \
OBS_CLASS="$OUTCOME_CLASS" \
OBS_EXIT="$EXIT" \
OBS_MTIME="$METRICS_MTIME" \
OBS_STDERR="$STDERR_HEAD" \
OBS_LOG="$LOG_FILE" \
python3 -c '
import json, os
entry = {
    "ts": os.environ["OBS_TS"],
    "agent": os.environ["OBS_AGENT"],
    "goal_id": os.environ["OBS_GOAL"],
    "outcome_class": os.environ["OBS_CLASS"],
    "exit": int(os.environ["OBS_EXIT"]),
    "metrics_mtime_after": os.environ["OBS_MTIME"],
    "stderr_head": (os.environ.get("OBS_STDERR") or None) if int(os.environ["OBS_EXIT"]) != 0 else None,
}
with open(os.environ["OBS_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(entry) + "\n")
'

# Fail-open at wrapper level: state-update never aborts on collector errors.
# Audit telemetry already captured above. Do not change this without revisiting
# the cadence-guarantee contract in world/conventions/outcome-observation.md.
exit 0
