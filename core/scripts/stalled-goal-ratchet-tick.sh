#!/usr/bin/env bash
# Stalled-goal-ratchet tick (, unit 6).
#
# stalled-goal-ratchet.sh takes 16 s alone and 44 to 183 s on a loaded box (92 to 96% of it is
# the selector's `blocked` call), and the deferrable battery leaves it a median 40 s of its
# 100 s behind group A: over 79 clean battery rows it was started in 7 and killed in 4. Its
# readings reached the baseline history (meta/audit-baselines.yaml) only through the
# BLIND-lane standalone fallback of aspirations-precheck: an LLM choice, made 12.9 times a day
# by accident. A recurring goal cannot own the cadence instead: the fleet's recurring goals
# declared at 3.2 h or less realise a mean gap of 4.0 to 10.7 h (a lane-driven goal is admitted
# at about 6x its interval, guard-7369), and the floor is 8 readings a day. So the TRIGGER moves
# to a tick, as cold-snapshot-tick.py () and housekeeping-tick.py moved theirs off the
# goal scorer. Only the trigger moved: stalled-goal-ratchet.sh and what it writes are untouched.
#
# This tick only ASKS. `--if-older-than-hours` measures only when the SHARED reading
# (stalled_goals.last_recorded in meta/audit-baselines.yaml) is that old, so N reducers asking
# cost N cheap reads and about one measurement per window. The stamp below is a spawn throttle
# for this box and nothing more: the cadence authority is the reading's own stamp, at the same
# fleet scope as the thing it paces (guard-2585). Two boxes that both find the reading stale
# inside one run's seconds both measure; that costs one extra history row (the file keeps the
# newest 50), never a missed reading.
#
# Same LOCAL-tick contract as the siblings (intake-pressure-tick.sh, aspirations-evict-tick.sh):
# a machine-local stamp, a per-box lock dir (a stale one is reclaimed after 2h), a BACKGROUNDED
# run, fail-open everywhere. The run is bounded where `timeout` exists, so a hung selector call
# cannot keep a process and the lock for 2h.
#
# Log: core/logs/stalled-goal-ratchet-tick.log, one header and the last 3 lines per pass.
# Test seams (tests only): STALLED_GOAL_RATCHET_TICK_RUNNER, STALLED_GOAL_RATCHET_TICK_STATE_DIR
# (holds the log, the stamp and the lock dir) and STALLED_GOAL_RATCHET_TICK_SYNC (run inline
# instead of backgrounded).
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_paths.sh"

RUNNER="${STALLED_GOAL_RATCHET_TICK_RUNNER:-$SCRIPT_DIR/stalled-goal-ratchet.sh}"
STATE_DIR="${STALLED_GOAL_RATCHET_TICK_STATE_DIR:-${CORE_ROOT:-$SCRIPT_DIR/..}/logs}"
LOG="$STATE_DIR/stalled-goal-ratchet-tick.log"
STAMP="$STATE_DIR/.stalled-goal-ratchet-tick-last-run"
LOCKDIR="$STATE_DIR/.stalled-goal-ratchet-tick-lock"
ASK_EVERY_S=1800   # how often this box asks; READING_EVERY_H decides whether anything is measured
READING_EVERY_H=2  # a reading is due once the shared one is this old: about 11 a day fleet-wide
RUN_BOUND_S=1200   # one measurement, where `timeout` exists
mkdir -p "$STATE_DIR" 2>/dev/null || true

# guard-879: forward the resolved paths to the python child explicitly.
export MIND_WORLD="${WORLD_PATH:-}" MIND_META="${META_PATH:-}"

# --- Spawn throttle (machine-local stamp). A stamp dated in the future is due.
if [ -f "$STAMP" ]; then
    now=$(date +%s)
    last=$(stat -c %Y "$STAMP" 2>/dev/null || stat -f %m "$STAMP" 2>/dev/null)
    case "$last" in ''|*[!0-9]*) last=0 ;; esac  # unreadable: GNU `stat -f` prints a report, not an mtime
    elapsed=$(( now - last ))
    [ "$elapsed" -lt 0 ] || [ "$elapsed" -ge "$ASK_EVERY_S" ] || exit 0
fi

# --- Per-box lock (a stale lock is reclaimed after 2h, mirroring the siblings) --
if ! mkdir "$LOCKDIR" 2>/dev/null; then
    lock_mtime=$(stat -c %Y "$LOCKDIR" 2>/dev/null || stat -f %m "$LOCKDIR" 2>/dev/null)
    case "$lock_mtime" in ''|*[!0-9]*) lock_mtime=$(date +%s) ;; esac  # vanished mid-check: fresh
    lock_age=$(( $(date +%s) - lock_mtime ))
    [ "$lock_age" -ge 7200 ] || exit 0
    rmdir "$LOCKDIR" 2>/dev/null || rm -rf "$LOCKDIR" 2>/dev/null || true
    mkdir "$LOCKDIR" 2>/dev/null || exit 0
fi

# --- The pass. Stamp and lock advance whatever the run returned, so a failing
# measurement is retried once per ASK_EVERY_S, not once per iteration.
run_pass() {
    local out rc
    local -a bound=()
    command -v timeout >/dev/null 2>&1 && bound=(timeout "$RUN_BOUND_S")
    out="$(${bound[@]+"${bound[@]}"} bash "$RUNNER" --if-older-than-hours "$READING_EVERY_H" 2>&1)"; rc=$?
    echo "--- $(date +%Y-%m-%dT%H:%M:%S) stalled-goal-ratchet tick rc=$rc agent=${MIND_AGENT:-unset} ---"
    printf '%s\n' "$out" | tail -n 3
    touch "$STAMP" 2>/dev/null || true
    rmdir "$LOCKDIR" 2>/dev/null || rm -rf "$LOCKDIR" 2>/dev/null || true
}

if [ -n "${STALLED_GOAL_RATCHET_TICK_SYNC:-}" ]; then
    run_pass >>"$LOG" 2>&1 </dev/null
else
    ( run_pass ) >>"$LOG" 2>&1 </dev/null &
fi

exit 0
