#!/usr/bin/env bash
# History-store vacuum cadence tick (-b; design -a in
# world/knowledge/tree/system/history-store-gc-cadence.md).
#
# The CAS-delta .history store's GC (_history_store.vacuum) had NO caller;
# orphaned blobs/patches accumulated (measured .history = 8.1G = 98% of
# WORLD_PATH). This tick invokes the archive-before-delete vacuum
# (history_vacuum_archive.py) on a 24h time-gate, per-box lock, and
# BACKGROUNDED so the ~114k-file walk never blocks iteration close.
#
# Wired into iteration-close.sh productivity-check maintenance sink beside
# evolution-stub-expiry.py / agent-watchdog.py --tick. Fail-open by design: a
# missed tick is fully recovered by the next iteration (idempotent + 24h gate),
# so it must never abort productivity-check. Self-scoped: .history is
# machine-local, so every box vacuums ITS OWN store; the per-box lock prevents
# concurrent vacuums when multiple agents share one box's .history.
#
# A FAILED vacuum is loud (). It does NOT advance the stamp; it writes
# .history/.vacuum-last-failure (one JSON line: ts, rc, base_dir, log), appends a
# dated "status": "failed" line to the log and prints a `!!` line on stderr (the
# call site's sink). That base is retried after history_vacuum.failure_retry_hours
# rather than on every tick, and in SYNC mode the tick exits 1. The cause: this
# box's vacuum exited 1 on every run for a month while `|| true` and an
# unconditional `touch` of the stamp reported each run as done.
#
# SAFE landing: history_vacuum.apply defaults false, so the backgrounded run
# ENUMERATES + reports only (no archive, no delete) until -c runs the
# positive control and flips apply=true.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_paths.sh"

ENTRY="$SCRIPT_DIR/history_vacuum_archive.py"
# Hand python a native path (): iteration-close.sh runs this tick with MSYS_NO_PATHCONV=1
# inherited, so the /c/... form is not converted. The config probe below then fails and resolves to
# disabled, and the vacuum never runs. No cygpath off Windows.
if command -v cygpath >/dev/null 2>&1; then ENTRY="$(cygpath -m "$ENTRY")"; fi
LOG="${HISTORY_VACUUM_TICK_LOG:-${CORE_ROOT:-$SCRIPT_DIR/..}/logs/history-vacuum-tick.log}"  # seam: tests only
mkdir -p "$(dirname "$LOG")" 2>/dev/null || true

# --- Config probe (single python read; fail-SAFE to disabled) -----------------
# Prints: "<enabled> <interval_hours> <reclaim_hours> <failure_retry_hours>".
# On ANY error the entry itself prints "false 24 2 6" (GC never runs on a bad
# config — a skipped GC is safe, an accidental delete is not).
probe="$(python3 "$ENTRY" --config-probe 2>/dev/null || echo "false 24 2 6")"
read -r ENABLED INTERVAL_HOURS RECLAIM_HOURS RETRY_HOURS <<EOF
$probe
EOF
ENABLED="${ENABLED:-false}"
INTERVAL_HOURS="${INTERVAL_HOURS:-24}"
RECLAIM_HOURS="${RECLAIM_HOURS:-2}"
RETRY_HOURS="${RETRY_HOURS:-6}"

if [ "$ENABLED" != "true" ]; then
    exit 0
fi

# Guard non-integer config against the arithmetic below (fail-safe).
case "$INTERVAL_HOURS" in ''|*[!0-9]*) INTERVAL_HOURS=24 ;; esac
case "$RECLAIM_HOURS" in ''|*[!0-9]*) RECLAIM_HOURS=2 ;; esac
case "$RETRY_HOURS" in ''|*[!0-9]*) RETRY_HOURS=6 ;; esac
INTERVAL_MIN=$((INTERVAL_HOURS * 60))
RECLAIM_MIN=$((RECLAIM_HOURS * 60))
RETRY_MIN=$((RETRY_HOURS * 60))

# One base: run the entry. Exit 0 advances the stamp and clears any failure
# marker. Anything else leaves the stamp alone and records the failure three
# ways: the marker, a dated log line and a `!!` line on stderr. The lock is
# released either way.
_vacuum_base() {  # BASE STAMP FAILMARK LOCKDIR
    local rc ts
    python3 "$ENTRY" --base-dir "$1" >>"$LOG" 2>&1
    rc=$?
    if [ "$rc" -eq 0 ]; then
        touch "$2" 2>/dev/null || true
        rm -f "$3" 2>/dev/null || true
    else
        ts="$(date -u +%Y-%m-%dT%H:%M:%S)"
        printf '{"ts": "%s", "status": "failed", "rc": %s, "base_dir": "%s", "log": "%s"}\n' \
            "$ts" "$rc" "${1//\\//}" "${LOG//\\//}" >"$3" 2>/dev/null || true
        printf '{"ts": "%s", "status": "failed", "rc": %s, "base_dir": "%s", "stamp_advanced": false}\n' \
            "$ts" "$rc" "${1//\\//}" >>"$LOG" 2>/dev/null || true
        echo "!! history-vacuum FAILED rc=$rc base=$1: stamp not advanced, retry after ${RETRY_HOURS}h; see $LOG" >&2
    fi
    rmdir "$4" 2>/dev/null || rm -rf "$4" 2>/dev/null || true
    return "$rc"
}
FAILED=0

# --- Base dirs ----------------------------------------------------------------
# Default: world + meta each have their own .history. Explicit positional
# args override (an operator can target one base for the deliberate backlog
# drain; tests pass a tmp base). HISTORY_VACUUM_TICK_SYNC runs the vacuum
# inline instead of backgrounded (deterministic cadence/lock tests).
if [ "$#" -gt 0 ]; then
    BASES=("$@")
else
    BASES=("${WORLD_DIR:-}" "${META_DIR:-}")
fi

for BASE in "${BASES[@]}"; do
    [ -n "$BASE" ] || continue
    HIST="$BASE/.history"
    [ -d "$HIST" ] || continue

    LOCKDIR="$HIST/.vacuum.lock.d"
    STAMP="$HIST/.vacuum-last-run"
    FAILMARK="$HIST/.vacuum-last-failure"

    # Stale-lock reclaim: a lock dir older than RECLAIM_HOURS is presumed dead
    # (the backgrounded run crashed before rmdir) and is reclaimed so GC is not
    # wedged forever.
    if [ -d "$LOCKDIR" ]; then
        if [ -n "$(find "$LOCKDIR" -maxdepth 0 -mmin +"$RECLAIM_MIN" 2>/dev/null)" ]; then
            rm -rf "$LOCKDIR" 2>/dev/null || true
        fi
    fi

    # 24h time-gate: skip when the stamp exists and is younger than the interval.
    if [ -f "$STAMP" ] && [ -z "$(find "$STAMP" -maxdepth 0 -mmin +"$INTERVAL_MIN" 2>/dev/null)" ]; then
        continue
    fi

    # Failure back-off: a base whose last run failed waits RETRY_HOURS. Session
    # start and iteration close both call this tick, and without the wait a
    # store outage would re-run the whole enumeration walk on every call.
    if [ -f "$FAILMARK" ] && [ -z "$(find "$FAILMARK" -maxdepth 0 -mmin +"$RETRY_MIN" 2>/dev/null)" ]; then
        continue
    fi

    # Acquire the per-box lock atomically. mkdir is atomic on POSIX + Windows
    # bash (portable, unlike flock). Failure => another vacuum holds it =>
    # clean no-op for this tick.
    if ! mkdir "$LOCKDIR" 2>/dev/null; then
        continue
    fi

    # Run the vacuum, then settle the stamp or the failure marker and release the
    # lock (_vacuum_base). Backgrounded by default so iteration close never
    # blocks on the walk; a crashed background run is recovered by the
    # stale-lock reclaim above. HISTORY_VACUUM_TICK_SYNC runs it inline (tests)
    # so the lifecycle completes before return and a failure reaches the exit code.
    if [ -n "${HISTORY_VACUUM_TICK_SYNC:-}" ]; then
        _vacuum_base "$BASE" "$STAMP" "$FAILMARK" "$LOCKDIR" || FAILED=1
    else
        _vacuum_base "$BASE" "$STAMP" "$FAILMARK" "$LOCKDIR" &
    fi
done

exit "$FAILED"
