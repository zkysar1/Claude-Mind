#!/usr/bin/env bash
# _daemon_host_hold.sh — WHO OWNS the pid in daemon.pid: this host or another one.
# Sourced by BOTH spawn/kill sites (one definition, two callers — the
# _daemon_env_scrub.sh pattern, guard-2676):
#
#   core/scripts/_runtime.sh        rt_spawn, rt_daemon_kill   (wrapper auto-respawn)
#   core/scripts/mind-api-start.sh                             (direct / --restart launcher)
#
# THE DEFECT (, measured 2026-09-25 on an arc-agi-3 vessel mind-workspace).
# The state dir is on a shared network filesystem, so a pid recorded in daemon.pid can belong to a
# daemon on the PEER host. Both sites decide "stale" with `kill -0 <pid>` on THIS
# host, which reads the peer's live daemon as dead and removes its pid/port files
# (spawn.log line 256: "stale PID file ... cleaning up", 32 s after the peer
# started and while it was still serving). When the number happens to name a local
# process, the same pid is read as an unresponsive daemon and signalled.
#
# THE SIGNAL. The daemon writes daemon.host (its hostname) when it publishes the
# pid, and refreshes that file's mtime every 10 s (mind_api/src/lifecycle.py
# touch_host_marker). So one file says whose pid it is AND whether that host is
# still serving. A heartbeat rather than a lock: it works however the daemon was
# started and on every platform this repo supports.
#
# THE WSL GUEST IS ANOTHER HOST (measured 2026-12-02). A WSL guest answers to the
# hostname of the Windows host it runs on, but has its own pid table and its own
# loopback: a native daemon's pid names nothing there and its port refuses. A launcher
# run in the guest (a bare `bash` from a native tool resolves to the guest's) therefore
# read a live native daemon as dead and removed its pid/port files, leaving the daemon
# serving and invisible to every wrapper. So the guest records and expects the name
# "<hostname>+wsl" ("+" is never part of a hostname), but only when the runtime dir is
# on a Windows drive mounted into the guest (/mnt/c/...): the one place a native process
# can be working in the same directory. A guest whose state is on its own filesystem is
# alone there and keeps the bare name. Python twin: lifecycle.local_host_id; the pair is
# pinned by test_daemon_foreign_host_hold.py.
#
# daemon_host_hold PID_FILE — sets three variables, prints nothing, returns 0:
#   _dhh_state  local | held | stale
#     local  no daemon.host beside the pid file, an empty one, or one naming this
#            host. Every daemon that predates the marker lands here: unchanged.
#     held   names ANOTHER host and was refreshed < _DHH_HOLD_SECONDS ago. That
#            daemon is live: leave its files alone, signal nothing, spawn nothing.
#     stale  names another host, not refreshed within the window. Its daemon is
#            gone so the files may go, but its pid is still not this host's to
#            probe or signal (a same-numbered local process is unrelated).
#   _dhh_host  the recorded host (empty when local)
#   _dhh_age   seconds since the last heartbeat (empty when local)
#
# _DHH_HOLD_SECONDS is the twin of HOST_HOLD_SECONDS in mind_api/src/lifecycle.py;
# core/scripts/tests/test_daemon_foreign_host_hold.py pins the pair.
_DHH_HOLD_SECONDS=120

# True inside a WSL guest: its kernel release names Microsoft ("microsoft-standard-WSL2",
# "Microsoft" on WSL1).
_dhh_wsl_guest() {
    case "$(uname -r 2>/dev/null)" in *[Mm]icrosoft*) return 0 ;; esac
    return 1
}

# True for a path on a Windows drive mounted into a WSL guest (/mnt/c/..., /mnt/d/...). The
# twin of lifecycle._on_windows_drive: both test the path as given, so they agree.
_dhh_windows_drive_path() {
    case "$1" in /mnt/[a-zA-Z]/*) return 0 ;; esac
    return 1
}

daemon_host_hold() {
    local pid_file="$1" marker recorded me mtime now
    _dhh_state=local
    _dhh_host=""
    _dhh_age=""
    marker="$(dirname "$pid_file")/daemon.host"
    [ -f "$marker" ] || return 0
    recorded="$(tr -d '[:space:]' < "$marker" 2>/dev/null | tr '[:upper:]' '[:lower:]')" || recorded=""
    [ -n "$recorded" ] || return 0
    me="$( (hostname 2>/dev/null || uname -n 2>/dev/null) | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')" || me=""
    # A host that cannot name itself cannot call another one foreign: do not guess.
    [ -n "$me" ] || return 0
    # The WSL guest and its Windows host are different hosts to each other (header).
    if _dhh_wsl_guest && _dhh_windows_drive_path "${marker%/*}"; then
        me="${me}+wsl"
    fi
    [ "$recorded" != "$me" ] || return 0
    # Whole seconds on purpose: a 120 s window needs no finer clock. A sub-second version
    # () read the nine-digit fraction as octal and aborted on a zero-padded one,
    # needed GNU `date +%N`, and failed the stat-guard lint; a test near the edge needs
    # margin, not precision ().
    mtime="$(stat -c %Y "$marker" 2>/dev/null || stat -f %m "$marker" 2>/dev/null)"
    case "$mtime" in ''|*[!0-9]*) mtime=0 ;; esac  # unreadable: GNU `stat -f` prints a report, not an mtime
    now="$(date +%s)"
    _dhh_host="$recorded"
    _dhh_age=$(( now - mtime ))
    if [ "$_dhh_age" -lt "$_DHH_HOLD_SECONDS" ]; then
        _dhh_state=held
    else
        _dhh_state=stale
    fi
    return 0
}
