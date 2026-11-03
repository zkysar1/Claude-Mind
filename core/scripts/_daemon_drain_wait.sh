#!/usr/bin/env bash
# _daemon_drain_wait.sh — WAIT FOR A STOPPING DAEMON TO FINISH THE REQUESTS IT IS
# SERVING before the caller reaps it. Sourced by BOTH kill sites (one definition,
# two callers — the _daemon_host_hold.sh pattern, guard-2676):
#
#   core/scripts/_runtime.sh        rt_daemon_kill    (wrapper auto-respawn, stale-code restart)
#   core/scripts/mind-api-start.sh  _kill_escalate    (direct / --restart launcher)
#
# THE DEFECT (). Both sites sent SIGTERM, probed /v1/admin/health for ~1.5 s,
# and force-killed whatever was left. The daemon closes its listening socket the moment
# it starts stopping, so the probe read "gone" within a fraction of a second whether or
# not the process had finished its requests — and the force-kill then cut every one
# still running. A write in flight at a recycle came back to its caller as a connection
# reset (curl 56, WRITE OUTCOME UNKNOWN, rb-12219).
#
# THE FIX IS TWO HALVES THAT ONLY WORK TOGETHER.
#   - The daemon (mind_api/src/server.py, drain_seconds) now stops accepting, closes its
#     socket, then waits up to MIND_API_DRAIN_SECONDS for the requests it is already
#     serving before it exits.
#   - THIS file: once the probe says the daemon stopped answering, wait for the PROCESS
#     to exit (bounded) instead of reaping it at once. The probe cannot say "finished":
#     a draining daemon has a closed socket and a live process.
#
# WHY THE BOUND IS MIND_API_DRAIN_SECONDS PLUS A MARGIN, AND WHY IT IS SMALL. The
# restart holds the wrapper-side spawn lock, and a caller that finds the lock held
# gives up after 7 s (rt_ensure_running: 2 s for the lock + RT_SPAWN_WAIT_MS) or 10 s
# (mind-api-start.sh). Both lock-loser waits are widened by daemon_drain_window_seconds
# so the drain does not turn into "daemon unreachable" for the sessions that arrive
# during it. 30 s is the ceiling: the lock goes stale at 45 s.
#
# daemon_drain_seconds         print the bound in whole seconds
# daemon_drain_window_seconds  print bound + margin, or 0 when the drain is off
# daemon_pid_running PID       0 while PID is a live, NON-zombie process
# daemon_drain_wait PID LOGFN  0 = PID is gone, 1 = still running at the bound
#
# Defaults and the cap are the twins of DEFAULT_DRAIN_SECONDS / MAX_DRAIN_SECONDS in
# mind_api/src/server.py; core/scripts/tests/test_daemon_drain_wait.py pins the pairs.
_DDW_DEFAULT_SECONDS=10
_DDW_MAX_SECONDS=30
_DDW_MARGIN_SECONDS=2

# MIND_API_DRAIN_SECONDS read exactly as server.drain_seconds() reads it: whole ASCII
# digits or the default, capped. A length test comes before the arithmetic because
# $(( 10#<20 digits> )) wraps instead of failing.
daemon_drain_seconds() {
    local v="${MIND_API_DRAIN_SECONDS:-}"
    v="${v//[[:space:]]/}"
    case "$v" in
        ''|*[!0-9]*) v=$_DDW_DEFAULT_SECONDS ;;
    esac
    if [ "${#v}" -gt 3 ]; then
        v=$_DDW_MAX_SECONDS
    else
        v=$(( 10#$v ))
        [ "$v" -le "$_DDW_MAX_SECONDS" ] || v=$_DDW_MAX_SECONDS
    fi
    printf '%s' "$v"
}

daemon_drain_window_seconds() {
    local d
    d="$(daemon_drain_seconds)"
    if [ "$d" -gt 0 ]; then
        printf '%s' $(( d + _DDW_MARGIN_SECONDS ))
    else
        printf '0'
    fi
}

# kill -0 also succeeds on a ZOMBIE (exited, not yet reaped by its parent). A daemon
# whose parent never reaps would then read "still running" for the whole bound on every
# restart, so the state letter in /proc is consulted where it exists.
daemon_pid_running() {
    local pid="$1" stat
    kill -0 "$pid" 2>/dev/null || return 1
    if [ -r "/proc/$pid/stat" ]; then
        stat="$(cat "/proc/$pid/stat" 2>/dev/null)" || return 1
        stat="${stat##*) }"
        [ "${stat%% *}" != "Z" ] || return 1
    fi
    return 0
}

# Call ONLY after the health probe has stopped answering, i.e. once the daemon has
# stopped accepting (its socket is closed). The caller keeps its force-kill: this
# only decides WHEN it runs, and the log line says what it cost when it still has to.
# Silent when the process is gone within a second, which is the common case, so the
# spawn log shows a drain only when there was one.
#
# MSYS / Cygwin: `kill -0` false-negatives against detached native-Windows processes
# (mind-api-start.sh, ), so there is no honest "still running" to wait on;
# return at once and keep the old behaviour. SIGTERM does not reach a native Windows
# daemon's handler either, so there is no drain to wait for there.
daemon_drain_wait() {
    local pid="$1" logfn="${2:-:}" drain bound waited=0 noted=0
    case "$(uname -s 2>/dev/null || echo unknown)" in
        MINGW*|MSYS*|CYGWIN*) return 0 ;;
    esac
    drain="$(daemon_drain_seconds)"
    [ "$drain" -gt 0 ] || return 0
    bound=$(( (drain + _DDW_MARGIN_SECONDS) * 10 ))
    while daemon_pid_running "$pid"; do
        if [ "$waited" -ge "$bound" ]; then
            "$logfn" "PID $pid still running $((drain + _DDW_MARGIN_SECONDS))s after it stopped answering — force-killing; requests it had not finished are cut"
            return 1
        fi
        if [ "$waited" -ge 10 ] && [ "$noted" = 0 ]; then
            noted=1
            "$logfn" "PID $pid stopped answering but is still running — draining in-flight requests (waiting up to $((drain + _DDW_MARGIN_SECONDS))s for it to exit before any force-kill)"
        fi
        sleep 0.1
        waited=$((waited + 1))
    done
    if [ "$noted" = 1 ]; then
        "$logfn" "PID $pid exited after a drain of ~$((waited / 10)).$((waited % 10))s"
    fi
    return 0
}
