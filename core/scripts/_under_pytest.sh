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
# parent chain still ends in the process that started it, and /proc says so. The
# predicate is true when PYTEST_CURRENT_TEST is set (the old signal, kept) OR this
# process or an ancestor has an argv item that names pytest:
#   pytest, py.test         exactly      (python -m pytest ...)
#   */pytest, */py.test                  (a console script path)
#   -mpytest                             (the joined form)
# OR an ancestor runs a TEST SCRIPT by hand: the script a shell or a python runs is a
# path whose basename starts with test_ and whose directory chain contains a tests
# folder (). `bash core/scripts/tests/test_guardrails_update_field_argv.sh`
# names no pytest and carries no PYTEST_CURRENT_TEST, so the pytest signal alone let it
# through and it booted a real daemon into the shared runtime dir that outlived the run.
# A shell test that needs a service sets its own runtime folder and stops it in a trap;
# this signal makes the shared-dir refusal hold for it too.
# Only the script itself counts, never what it is given: a note that ends in a test path
# and a test path handed to another tool are arguments of an ordinary call, and refusing
# those would keep a store write from starting its service.
# A path that does not begin at the root (`bash test_x.sh` from inside the folder,
# `./test_x.sh`) need not name its tests folder, so the process is asked where it was
# started: PWD in its start environment, and its working folder now ().
# Whole items only, never a substring: a shell whose command line merely mentions
# pytest is ONE item with spaces and does not match. Pid 1 is examined too, because a
# container can run pytest as its entrypoint.
#
# FAIL-OPEN, ON PURPOSE. Where /proc cannot be read (a host without it, a hidepid
# mount) the walk ends and the answer is "not under pytest": exactly the old env-var
# behaviour, never a new refusal on a box that cannot be asked. The two wrong answers
# cost differently: a wrong "yes" refuses one spawn whose message names its escape
# hatches (RT_DIR to a tmp dir, MIND_ALLOW_SHARED_DAEMON_FROM_TEST=1, RT_NO_AUTOSPAWN=1);
# a wrong "no" is the incident above.
# NOT SEEN: a wrapper that outlives its killed test shell is handed to pid 1, and its chain
# no longer names the test. A test that is sourced or read from standard input is no
# argument of its shell, so it is not named either.
#
# CONTRACT: under_pytest [START_PID [PROC_ROOT]]
#   START_PID   where the walk starts (default: this shell); PROC_ROOT defaults to /proc.
#               Both are parameters, not env seams, so a unit test can hand the walk a
#               fake /proc tree.
#   rc 0        under pytest; _up_how holds the evidence, for the caller's message
#   rc 1        not under pytest, or the chain could not be read
# DOMAIN-FREE: names pytest and /proc only.

# _up_started_in PROC_DIR: sets the caller's _up_pwd (the folder the process was started
# from, as its starter exported it) and _up_cwd (its working folder now); empty when unread.
_up_started_in() {
    local _up_item=""
    _up_pwd=""
    if [ -r "$1/environ" ]; then
        while IFS= read -r -d '' _up_item || [ -n "$_up_item" ]; do
            case "$_up_item" in
                PWD=*) _up_pwd="${_up_item#PWD=}"; break ;;
            esac
        done 2>/dev/null < "$1/environ" || true
    fi
    _up_cwd="$({ cd -P "$1/cwd" && pwd -P; } 2>/dev/null)" || _up_cwd=""
}

under_pytest() {
    _up_how=""
    if [ -n "${PYTEST_CURRENT_TEST:-}" ]; then
        _up_how="${PYTEST_CURRENT_TEST}"
        return 0
    fi
    local _up_pid="${1:-$$}" _up_root="${2:-/proc}" _up_hops=0
    local _up_arg="" _up_stat="" _up_rest="" _up_ppid="" _up_base="" _up_dir="" _up_look=""
    local _up_pwd="" _up_cwd=""
    while [ "$_up_hops" -lt 40 ]; do
        case "$_up_pid" in ''|*[!0-9]*) return 1 ;; esac
        [ "$_up_pid" -ge 1 ] || return 1
        if [ -r "$_up_root/$_up_pid/cmdline" ]; then
            _up_look="program"
            # argv is NUL separated; a final item may arrive without its NUL.
            while IFS= read -r -d '' _up_arg || [ -n "$_up_arg" ]; do
                case "$_up_arg" in
                    pytest|py.test|-mpytest|*/pytest|*/py.test)
                        _up_how="pytest ancestor pid $_up_pid, env var absent"
                        return 0 ;;
                esac
                # : a test script run by hand. The first item is the program; when
                # that is a shell or a python, the first item after it that is no option is
                # the script it runs, and only that one is looked at. After -c or -m there is
                # no script. An option with a value (bash -o pipefail x.sh) ends the look too:
                # that call is no test, as before. The script counts when its basename starts
                # with test_ and its directory chain holds a tests folder: split at the LAST
                # slash; a path with no slash has an empty directory.
                _up_base="${_up_arg##*/}"
                case "$_up_look" in
                    program)
                        case "$_up_base" in
                            bash|bash.exe|sh|sh.exe|dash|python*) _up_look="script" ;;
                            *) _up_look="done" ;;
                        esac
                        continue ;;
                    done) continue ;;
                esac
                case "$_up_arg" in
                    --*) continue ;;
                    -*c|-m) _up_look="done"; continue ;;
                    -*) continue ;;
                esac
                _up_look="done"
                case "$_up_base" in
                    test_*) ;;
                    *) continue ;;
                esac
                case "$_up_arg" in
                    */*) _up_dir="${_up_arg%/*}" ;;
                    *)   _up_dir="" ;;
                esac
                case "$_up_arg" in
                    /*|[A-Za-z]:[/\\]*) ;;
                    *)  _up_started_in "$_up_root/$_up_pid"
                        _up_dir="$_up_pwd/$_up_dir/:/$_up_cwd/$_up_dir" ;;
                esac
                case "/$_up_dir/" in
                    */tests/*)
                        _up_how="test script ancestor pid $_up_pid ($_up_arg), env var absent"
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
