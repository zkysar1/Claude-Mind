#!/usr/bin/env bash
# _under_pytest.sh -- is this process running beneath a pytest process?
# Sourced, in the cold spawn path only, by BOTH daemon-spawn chokepoints. One
# definition, two callers (the _protected_root_gate.sh pattern, guard-2676):
#
#   core/scripts/_runtime.sh        rt_shared_claim_from_pytest   (wrapper auto-spawn path)
#   core/scripts/mind-api-start.sh                                (direct / hook / /start path)
#
# THE DEFECT (). The shared-runtime claim gate () recognised
# "a test is calling" by ONE env var, PYTEST_CURRENT_TEST, and the opt-out of
# auto-spawn is a second one, RT_NO_AUTOSPAWN. A test that runs a wrapper with an
# environment built from scratch (an env= dict holding PATH, HOME and little else,
# a deliberate hermetic habit) drops BOTH, so every gate read "not a test, no pin"
# and the wrapper booted a real daemon into the shared runtime dir. That daemon was
# detached (parent pid 1), so it outlived the run. Measured: one scoped CI run, cut
# by its time limit, left a daemon alive in the CI clone for about twenty hours, and
# the runs after it found it answering and failed against it. guard-1547 had
# recorded the door as a convention a test author must remember (carry the pin into
# a from-scratch env); this predicate makes the refusal hold without the author.
#
# THE SIGNAL. A child cannot scrub its own ancestry: whatever env= it was given, its
# parent chain still ends in the pytest process, and /proc says so. The predicate is
# true when PYTEST_CURRENT_TEST is set (the old signal, kept) OR this process or an
# ancestor has an argv item that names pytest:
#   pytest, py.test         exactly      (python -m pytest ...)
#   */pytest, */py.test                  (a console script path)
#   -mpytest                             (the joined form)
# Whole items only, never a substring: a shell whose command line merely mentions
# pytest is ONE item with spaces and does not match. Pid 1 is examined too, because
# a container can run pytest as its entrypoint.
#
# FAIL-OPEN, ON PURPOSE. Where /proc cannot be read (a host without it, a hidepid
# mount) the walk ends and the answer is "not under pytest": exactly the old env-var
# behaviour, never a new refusal on a box that cannot be asked. The two wrong answers
# cost differently: a wrong "yes" refuses one spawn whose message names its escape
# hatches (RT_DIR to a tmp dir, MIND_ALLOW_SHARED_DAEMON_FROM_TEST=1, RT_NO_AUTOSPAWN=1);
# a wrong "no" is the incident above.
#
# CONTRACT: under_pytest [START_PID [PROC_ROOT]]
#   START_PID   where the walk starts (default: this shell); PROC_ROOT defaults to /proc.
#               Both are parameters, not env seams, so a unit test can hand the walk a
#               fake /proc tree.
#   rc 0        under pytest; _up_how holds the evidence, for the caller's message
#   rc 1        not under pytest, or the chain could not be read
# DOMAIN-FREE: names pytest and /proc only.

under_pytest() {
    _up_how=""
    if [ -n "${PYTEST_CURRENT_TEST:-}" ]; then
        _up_how="${PYTEST_CURRENT_TEST}"
        return 0
    fi
    local _up_pid="${1:-$$}" _up_root="${2:-/proc}" _up_hops=0
    local _up_arg="" _up_stat="" _up_rest="" _up_ppid=""
    while [ "$_up_hops" -lt 40 ]; do
        case "$_up_pid" in ''|*[!0-9]*) return 1 ;; esac
        [ "$_up_pid" -ge 1 ] || return 1
        if [ -r "$_up_root/$_up_pid/cmdline" ]; then
            # argv is NUL separated; a final item may arrive without its NUL.
            while IFS= read -r -d '' _up_arg || [ -n "$_up_arg" ]; do
                case "$_up_arg" in
                    pytest|py.test|-mpytest|*/pytest|*/py.test)
                        _up_how="pytest ancestor pid $_up_pid, env var absent"
                        return 0 ;;
                esac
            done < "$_up_root/$_up_pid/cmdline"
        fi
        [ -r "$_up_root/$_up_pid/stat" ] || return 1
        IFS= read -r _up_stat < "$_up_root/$_up_pid/stat" || [ -n "$_up_stat" ] || return 1
        # "pid (comm) state ppid ...": comm may hold spaces and parens, so cut at the LAST ") ".
        _up_rest="${_up_stat##*) }"
        _up_rest="${_up_rest#* }"
        _up_ppid="${_up_rest%% *}"
        case "$_up_ppid" in ''|*[!0-9]*) return 1 ;; esac
        [ "$_up_ppid" != "$_up_pid" ] || return 1
        _up_pid="$_up_ppid"
        _up_hops=$((_up_hops + 1))
    done
    return 1
}
