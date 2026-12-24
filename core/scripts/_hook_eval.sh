#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# _hook_eval.sh -- the ONE loopback hop an advisory hook launcher may try before its own local body ().
# This file IS that hop: owner decision c142 (board msg-20261017-174636-bravo-350), hook-tax plan sections 3 and 7.
#
# A launcher sources it BEFORE _paths.sh and _platform.sh (they are the cost it avoids), then runs its original body
# unchanged if the hop did not serve the call:
#
#   if [ "${HOOKS_DAEMON_ENABLED:-1}" != 0 ]; then
#     source "${BASH_SOURCE[0]%/*}/_hook_eval.sh" 2>/dev/null && hook_eval_try <hook-id> <event> [<event>...] && exit 0
#   fi
#   ... the launcher's original body, which reads stdin as it always did ...
#
# GATES. The refusing PreToolUse gates use the same hop (), with HOOK_EVAL_MAX_TIME_S=5 and their own switch
# GATES_DAEMON_ENABLED=0. Because only the silent pass is taken from the daemon, a refusal or an advisory is always
# produced by the local script: every other answer, or no answer, runs it.
#
# hook_eval_try makes ONE `POST /v1/hooks/eval` to the already-running daemon and returns 0 ONLY when the daemon
# answered 200 with the silent-pass body, so "exit 0, print nothing" is exactly what the local body would have done.
# Every other outcome returns 1 and the launcher runs its body: flag off, no daemon, a daemon that refuses or times
# out or declines this call (409 needs_local_body), any other body, or a process that cannot say who it is. It never
# spawns the daemon (plan A8), never pipes (the response goes to a file, guard-4361), and never exits the caller.
#
# STDIN. The envelope needs the payload, so stdin is read ONCE, in blocks, by `timeout $HOOK_STDIN_TIMEOUT_S cat`
# (default 8, the bound of hook_helpers._read_stdin_bounded; rb-1568). Not by bash's own `read`, which takes a pipe one
# byte at a time: measured 3 / 14 / 101 / 430 ms for 1 / 10 / 100 / 300 KB against 3 / 4 / 7 / 11 ms for this, and a
# PostToolUse payload can carry whole files, so the byte-wise read made the hop slower than the 51 ms body it replaces.
# Where `timeout` is missing or cannot run, nothing was taken and there is no hop. On MSYS/Cygwin there is none either:
# a Windows pipe read cannot be interrupted, so `timeout` would not bound it. The one exception is a launcher that sets
# HOOK_EVAL_ON_MSYS=1, saying its handler reads a Windows payload, while the hook dispatcher runs it: the dispatcher
# closes each child's stdin after the payload and says so in HOOK_DISPATCHER_STDIN_EOF=1, so the read ends at EOF
# (, ).
# Putting stdin back is THIS file's job, not the launcher's: whenever the call is not served, hook_eval_try re-opens
# fd 0 on the exact bytes it took, so the launcher's body needs no replay code and cannot disagree with the helper
# about it (a two-file contract lost real hook input once while the pair was being edited). The bytes live in a shell
# variable that is never exported, and is unset before return: a payload in the environment makes the next exec fail
# E2BIG once it passes ~128 KB (guard-1187). Every check that needs no stdin runs first, so a skipped hop leaves stdin
# untouched and costs nothing.
#
# IDENTITY. The agent is found in the local script's own order: $MIND_AGENT, then
# agents/*/sessions/<sid>/binding.yaml. A session whose binding was reaped (rb-3130) resolves nothing here and runs
# the local body, which has further tiers. The sid comes out of the payload; the daemon cross-checks it.
#
# TOKEN. A daemon with MIND_API_TOKEN set answers every request without a bearer 401 (FR-4, ). This client
# does not deliver one yet, so where a token is configured it does not try: paying for a hop that is certain to be
# refused would make that box slower than the old path. Lifting this means delivering the bearer the way
# _rt_curl_bearer does (a config on a private fd, never argv).
#
# SKIP WINDOW. A daemon that refuses the connection (curl rc 7) or does not answer in time (rc 28) is down or wedged, and
# is not asked again for HOOK_EVAL_SKIP_S seconds (a positive whole number, default 30). The failure writes the expiry, in
# epoch seconds, to hook-eval-skip beside daemon.port; the checks that leave stdin untouched read it, so a skipped hop
# costs a file read and no fork. Without it every call pays the full 2 s, and presence-tick fires before and after every
# tool call. The window ends at once when the daemon publishes its port again (daemon.port newer than the marker: a
# restart since the failure). A marker that is not a number, or is more than one window ahead, counts for nothing, so a
# clock that stepped back cannot switch the hop off for days. A decline (409) or any other HTTP answer proves the daemon is
# up and starts no window. A marker that cannot be read or written is no window and no error: the hook never fails on it.
#
# COUNT. Every call that considers the hop ends in one counted outcome, so a soak can state a miss rate (hook-tax plan
# outcome 3: under 1% of calls). One byte is appended to <runtime dir>/hook-eval-count.<hook-id>.<class> and the count
# is the file's size: an O_APPEND write of one byte cannot interleave with another process's, costs one builtin and no
# fork, and needs no lock and no parser. The classes are HOOK_EVAL_CLASSES: `served` (the silent pass) and the misses
# `declined` (the daemon answered 409 needs_local_body: it chose not to serve this call, which is by design, but the
# call still pays the hop and then the old path), `skip` (a skip window was open: no attempt), `noport` (no readable
# daemon.port: no daemon is running), `refused` (curl rc 7), `timeout` (rc 28), `http` (rc 22 with any other status: a
# 4xx or a 5xx), `curl` (any other curl failure) and `body` (a 200 that was not the silent pass). The status is curl's
# own `-w`, written after the body into the response file and read when curl exits 22. `skip` and `noport` are time the
# daemon was away; they stay apart from the per-call failures because a failure count under repeated attempts measures
# the length of an outage, not how often a call failed. `declined` stays apart for the opposite reason: it is the daemon
# working as designed, and summed into the failures it makes a hook that is mostly declined look broken (guard-4178). A
# call that never considers the hop (flag off, a token configured, no `timeout`, a payload that does not reach EOF, an
# event or an identity the hop does not serve) is not counted: it is not a miss. A miss costs only the old path, because
# the local body runs in the same call, so nothing is deferred and there is no spool to drain. Counts are per box (the
# runtime dir is machine-local) and are never reset; a soak reads them at its start and end (hook-eval-census.sh). A
# count that cannot be written is no count and no error: the hook never fails on it.
#
# EVENT. The launcher names the events it serves ($2 onward) and the payload must say one of them in hook_event_name, or there is no
# hop and the local body runs. presence-tick is bound to PreToolUse and PostToolUse under ONE command string and the harness gives
# both the same environment, so the launcher cannot tell them apart before it reads stdin: it names every event the daemon serves
# for it, and the envelope carries the one the payload names. A launcher that named an event the daemon does not serve would pay a
# loopback round trip to be told 404 on each such call. The check is a regex on the bytes already read. A payload that does not
# name its event is not served (both hosts name it; the local script reads a missing name as Post).

HOOK_EVAL_CLASSES="served declined skip noport refused timeout curl http body"

# _hook_eval_count <runtime dir> <hook-id> <class>: one outcome, see COUNT above. Silent on every failure. A test run counts
# only into a runtime it named (RT_PORT_FILE or RT_DIR): under pytest the checkout's own mind_api/state takes nothing, so a
# suite that runs the real wrappers adds no outcome a soak would read as a real call's ().
_hook_eval_count() { [[ -n ${PYTEST_CURRENT_TEST-} && -z ${RT_PORT_FILE-}${RT_DIR-} ]] || { printf . >> "$1/hook-eval-count.$2.$3"; } 2>/dev/null || :; }

# The public entry point: the attempt, then stdin put back unless the call was served (the caller exits then).
hook_eval_try() {
    local rc=0
    _hook_eval_attempt "$@" || rc=$?
    if (( rc != 0 )) && [[ -n ${HOOK_EVAL_STDIN+x} ]]; then
        exec 0< <(printf '%s' "$HOOK_EVAL_STDIN")
    fi
    unset HOOK_EVAL_STDIN
    return "$rc"
}

_hook_eval_attempt() {
    local hook_id="${1:-}" event="" root="${BASH_SOURCE[0]%/*}/../.." ev="" served=0
    local -a events=("${@:2}")
    local raw="" payload="" rc=0 sid="" agent="${MIND_AGENT:-}" cwd="$PWD" f="" port="" port_file="" code=""
    local envelope="" resp="" body="" crc=0 head="" re_sid='"session_id"[[:space:]]*:[[:space:]]*"([A-Za-z0-9._-]+)"'
    local re_event='"hook_event_name"[[:space:]]*:[[:space:]]*"([A-Za-z]+)"'
    local tmo="${HOOK_STDIN_TIMEOUT_S:-8}" win="${HOOK_EVAL_SKIP_S:-30}" skip="" skip_until="" now="" dir="" cls=""
    local maxt="${HOOK_EVAL_MAX_TIME_S:-2}"      # a gate launcher passes 5 (hook-tax stage 2)
    [[ $maxt =~ ^[1-9][0-9]?$ ]] || maxt=2
    unset HOOK_EVAL_STDIN

    [[ $hook_id =~ ^[a-z][a-z0-9-]*$ ]] || return 1
    (( ${#events[@]} > 0 )) || return 1
    for ev in "${events[@]}"; do [[ $ev =~ ^[A-Za-z]+$ ]] || return 1; done

    # --- checks that leave stdin untouched ---
    [[ -z ${MIND_API_TOKEN:-} ]] || return 1
    if [[ -r $root/.env.local ]]; then
        body=$(<"$root/.env.local")
        [[ $body != *MIND_API_TOKEN* ]] || return 1
        body=""
    fi
    port_file="${RT_PORT_FILE:-${RT_DIR:-$root/mind_api/state}/daemon.port}"
    dir=${port_file%/*}
    [[ -r $port_file ]] || { _hook_eval_count "$dir" "$hook_id" noport; return 1; }
    { read -r port < "$port_file"; } 2>/dev/null
    [[ $port =~ ^[0-9]{1,5}$ ]] || { _hook_eval_count "$dir" "$hook_id" noport; return 1; }
    # cwd travels in the envelope as a JSON string; one that would need escaping is not worth a hop.
    [[ $cwd == /* && $cwd != *[\"\\]* && ! $cwd =~ [[:cntrl:]] ]] || return 1
    [[ $tmo =~ ^[1-9][0-9]*$ ]] || tmo=8       # timeout reads 0 as "no bound at all"
    [[ $OSTYPE != msys* && $OSTYPE != cygwin* ]] || [[ ${HOOK_EVAL_ON_MSYS:-} == 1 && ${HOOK_DISPATCHER_STDIN_EOF:-} == 1 ]] || return 1
    # A window the last failure opened and the daemon has not outlived (see SKIP WINDOW above).
    [[ $win =~ ^[1-9][0-9]{0,5}$ ]] || win=30
    skip="${port_file%/*}/hook-eval-skip"
    if [[ -f $skip && ! $port_file -nt $skip ]]; then
        { read -r skip_until < "$skip"; } 2>/dev/null || :
        printf -v now '%(%s)T' -1 2>/dev/null
        if [[ $skip_until =~ ^[0-9]{1,12}$ && $now =~ ^[0-9]+$ ]] &&
           (( 10#$skip_until > 10#$now && 10#$skip_until - 10#$now <= win )); then
            _hook_eval_count "$dir" "$hook_id" skip
            return 1
        fi
    fi

    # --- the payload: read once, in blocks, bounded ---
    raw=$(timeout "$tmo" cat 2>/dev/null; printf 'x%03d' "$?")
    rc=255 payload=$raw                # no trailer = the substitution died: all of it is payload, less trailing newlines
    if [[ ${raw: -4} =~ ^x([0-9]{3})$ ]]; then rc=$((10#${BASH_REMATCH[1]})); payload=${raw:0:${#raw}-4}; fi
    [[ -z $payload ]] || HOOK_EVAL_STDIN=$payload      # whatever was taken is what hook_eval_try puts back
    (( rc == 0 )) || return 1          # 0 = EOF. 124 = the bound fired. Anything else: timeout or cat could not run.

    # --- the event: the payload must name one this launcher serves (see EVENT above) ---
    head=${payload:0:16384}
    [[ $head =~ $re_event ]] || return 1
    event=${BASH_REMATCH[1]}
    for ev in "${events[@]}"; do [[ $ev == "$event" ]] && served=1; done
    (( served )) || return 1

    # --- who is calling ---
    [[ $head =~ $re_sid ]] || return 1
    sid=${BASH_REMATCH[1]}
    [[ $sid != *..* ]] || return 1
    if [[ -z $agent ]]; then
        for f in "$root"/agents/*/sessions/"$sid"/binding.yaml; do
            [[ -f $f ]] || continue
            agent=${f%/sessions/*}
            agent=${agent##*/}
            [[ $agent =~ ^[a-z][a-z0-9-]*$ ]] && break
            agent=""
        done
    fi
    [[ $agent =~ ^[a-z0-9][a-z0-9_-]{0,63}$ ]] || return 1

    # --- one call, response to a file, never a pipe ---
    printf -v envelope '{"v":1,"agent":"%s","sid":"%s","cwd":"%s","event":"%s","hook_id":"%s","payload":%s}' \
        "$agent" "$sid" "$cwd" "$event" "$hook_id" "$payload"
    resp="${TMPDIR:-/tmp}/hook-eval.$$.$RANDOM"
    curl -s --fail --noproxy '*' --connect-timeout 1 --max-time "$maxt" -w '\n%{http_code}' \
        -H "X-Mind-Agent: $agent" -H "X-Mind-Home: $root" -H 'Content-Type: application/json' \
        --data-binary @- "http://127.0.0.1:$port/v1/hooks/eval" <<<"$envelope" 2>/dev/null >"$resp" || crc=$?
    if [[ -e $resp ]]; then
        body=$(<"$resp")
        rm -f "$resp"
    fi
    code=${body##*$'\n'}               # curl's own status, the file's last line (--fail keeps an error body out)
    if (( crc == 7 || crc == 28 )); then       # refused, or no answer in time: stop asking for a while
        printf -v now '%(%s)T' -1 2>/dev/null
        if [[ $now =~ ^[0-9]+$ ]]; then
            { printf '%s\n' "$(( 10#$now + win ))" > "$skip"; } 2>/dev/null || :
        fi
    fi
    # The silent pass is recognised by its pinned tail (test_hooks_eval.py), with no JSON parser.
    case $crc in
        0) [[ $body == *'"exit_code": 0, "stdout": "", "stderr": ""'* ]] && cls=served || cls=body ;;
        7) cls=refused ;;
        28) cls=timeout ;;
        22) [[ $code == 409 ]] && cls=declined || cls=http ;;
        *) cls=curl ;;
    esac
    _hook_eval_count "$dir" "$hook_id" "$cls"
    [[ $cls == served ]]
}
