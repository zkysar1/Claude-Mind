#!/usr/bin/env bash
# Intake-pressure tick (owner directive 2026-10-28;
# world/conventions/goal-intake-management.md §3a).
#
# intake_pressure.py measures how many days of executable work the world queue
# holds at the fleet's measured completion rate, and publishes ONE reading for the
# fleet: world/readings/intake-pressure.json. Two consumers read it and nothing
# else writes it: the intake gate (gates/intake_route.py) parks optional
# self-generated goals as candidates while it says `pressured`, and groom.py holds
# non-HIGH promotes to promote_cap_under_pressure (a strategic-focus lane's own
# candidate is judged on that lane's queue instead: focus_lane_relief, §3a).
#
# This tick only ASKS. `ensure` measures only when the SHARED reading is older than
# candidate_tier.pressure.recompute_hours (rb-100332), so N boxes ticking cost N
# small reads and one measurement per window. The stamp below is a spawn throttle
# for this box and nothing more: the cadence authority is the reading's own
# computed_at, at the same fleet scope as the effect it gates (guard-2585). A
# missed tick costs only freshness: a reading older than stale_after_hours reads
# as `normal` (I1, fail open).
#
# Same LOCAL-tick contract as the siblings (aspirations-evict-tick.sh,
# composite-gc-tick.sh): a machine-local stamp, a per-box lock dir (a stale one is
# reclaimed after 2h), a BACKGROUNDED run, fail-open everywhere. There is no config
# probe here: `ensure` reads core/config/aspirations.yaml § candidate_tier.pressure
# itself and answers DISABLED at once when it is off, so the config has one reader.
#
# Log: core/logs/intake-pressure-tick.log, one header and the one-line result per pass.
# Test seams (tests only): INTAKE_PRESSURE_TICK_RUNNER, INTAKE_PRESSURE_TICK_STATE_DIR
# (holds the log, the stamp and the lock dir) and INTAKE_PRESSURE_TICK_SYNC (run
# inline instead of backgrounded).
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_paths.sh"

RUNNER="${INTAKE_PRESSURE_TICK_RUNNER:-$SCRIPT_DIR/intake_pressure.py}"
STATE_DIR="${INTAKE_PRESSURE_TICK_STATE_DIR:-${CORE_ROOT:-$SCRIPT_DIR/..}/logs}"
LOG="$STATE_DIR/intake-pressure-tick.log"
STAMP="$STATE_DIR/.intake-pressure-tick-last-run"
LOCKDIR="$STATE_DIR/.intake-pressure-tick-lock"
ASK_EVERY_S=1800   # how often this box asks; recompute_hours decides whether anything is measured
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

# --- The pass. Stamp and lock advance whatever `ensure` returned, so a failing
# measurement is retried once per ASK_EVERY_S, not once per iteration.
run_pass() {
    local out rc
    out="$(python3 "$RUNNER" ensure 2>&1)"; rc=$?
    echo "--- $(date +%Y-%m-%dT%H:%M:%S) intake-pressure tick rc=$rc agent=${MIND_AGENT:-unset} ---"
    printf '%s\n' "$out" | tail -n 3
    touch "$STAMP" 2>/dev/null || true
    rmdir "$LOCKDIR" 2>/dev/null || rm -rf "$LOCKDIR" 2>/dev/null || true
}

if [ -n "${INTAKE_PRESSURE_TICK_SYNC:-}" ]; then
    run_pass >>"$LOG" 2>&1 </dev/null
else
    ( run_pass ) >>"$LOG" 2>&1 </dev/null &
fi

exit 0
