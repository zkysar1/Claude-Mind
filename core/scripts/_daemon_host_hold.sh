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
#            The same for a copied home: its files name the original's daemon.
#            And for a number that some other program of this host has now, be it
#            the daemon of another home.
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

# _dhh_health PORT SECONDS PROJECT_ROOT: what the daemon on PORT answers that home to a health question, and
# the HTTP code in a last line. The shell client's own probe asks it, with the token where there is one. The
# launcher has no such probe and asks without a token. A daemon that wants one answers 401 before it looks at
# the home: only then the launcher borrows the probe, in this subshell, and goes on without a token itself.
# When that brings nothing better, the 401 stands.
_dhh_health() (
    url="http://127.0.0.1:$1/v1/admin/health" got=""
    if ! declare -F _rt_health_curl > /dev/null; then
        got="$(curl -s --noproxy '*' -w '\n%{http_code}' --max-time "$2" -H "X-Mind-Home: $3" "$url" 2>/dev/null)" || true
        [ "${got##*$'\n'}" != 401 ] || source "${BASH_SOURCE[0]%/*}/_runtime.sh" > /dev/null 2>&1 || true
    fi
    if declare -F _rt_health_curl > /dev/null; then
        again="$(PROJECT_ROOT="$3" _rt_health_curl -s --noproxy '*' -w '\n%{http_code}' --max-time "$2" "$url" 2>/dev/null)" \
            && got="$again"
    fi
    printf '%s' "$got"
)

# _dhh_other_program PID STATE_DIR: true when the process of that number is no daemon of this home. A daemon that
# a power cut or the end of its container stopped leaves its files, and after that any program can have the number:
# the next start ended it. With several homes on one machine it is easily the daemon of another one, because they
# start together. And where the daemon and the agent run in a PID namespace each (arm-pidns-exec), it is always
# another program: both count from 1, so the daemon's 2 is, seen by the agent's commands, the program they run in,
# and a daemon that merely stopped cost the agent its session. Not this home's daemon is a process whose command
# line names none, one without a command line (a kernel thread, or one that has ended), and a daemon that works in
# another folder. One that is gone or cannot be read counts as this home's, as before. So does each one on Windows:
# daemon.pid holds a native number there, and the force-kill looks at its command line itself.
_dhh_other_program() {
    local line home
    case "$(uname -s 2>/dev/null)" in MINGW*|MSYS*|CYGWIN*) return 1 ;; esac
    case "$1" in ''|*[!0-9]*) return 1 ;; esac
    if ! line="$( (tr '\0' ' ' < "/proc/$1/cmdline") 2>/dev/null)"; then
        # No /proc on macOS. -ww: its ps cuts the line at 79 characters otherwise, and python's path alone is longer.
        line="$(ps -ww -o args= -p "$1" 2>/dev/null)" || line=""
        [ -n "$line" ] || return 1
    fi
    case "$line" in *mind_api.src*) ;; *) return 0 ;; esac
    # A daemon works in its home. Only a state dir in one of its usual places tells which home that is here.
    case "$2" in */mind_api/state) home="${2%/mind_api/state}" ;; *) return 1 ;; esac
    [ -d "/proc/$1/cwd/" ] && ! [ "/proc/$1/cwd" -ef "${home%/.mind-data}" ]
}

daemon_host_hold() {
    local dir port="" pid=""
    _dhh_by_marker "$1"
    # A marker of another host has decided: whoever answers on that port here is a daemon of some other home.
    [ "$_dhh_state" = local ] || return 0
    dir="$(dirname "$1")"
    { read -r pid < "$1"; } 2>/dev/null || true
    if _dhh_other_program "$pid" "$dir"; then
        _dhh_state=stale _dhh_host="(this one, where another program has that number now)" _dhh_age="?"
        return 0
    fi
    # "cp -a" of a home brings the pointer files of the original's daemon along, and a marker that names this
    # host. That daemon says so itself (421 home_copied, mind_api/src/server.py): the files may go, its pid is
    # not ours to signal.
    { read -r port < "$dir/daemon.port"; } 2>/dev/null || true
    case "$port" in ''|*[!0-9]*) return 0 ;; esac
    case "$(_dhh_health "$port" 1 "${dir%/mind_api/state}")" in
        *'"home_copied"'*) _dhh_state=stale _dhh_host="(the home this one was copied from)" _dhh_age=0 ;;
    esac
    return 0
}

_dhh_by_marker() {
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
