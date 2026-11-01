#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# _hook_stdin.sh -- a TOTAL-time bound on a hook entry point's stdin read ().
#
# `payload=$(cat)` blocks until EOF, and EOF needs EVERY holder of the pipe's write end to close it. A hook whose stdin is an inherited,
# never-closed pipe or socket never gets it: owncloud-push-on-write.sh sat in that read for 25 hours. So the bound has to be a TOTAL-time
# bound (`timeout N cat`), not a first-byte or first-line probe: the real signature (guard-664, rb-1568) is a hook that already HOLDS its
# whole payload while the writer never closes the pipe, so a probe returns at once and the `cat` behind it blocks forever.
# hook_helpers._read_stdin_bounded is this file's Python twin; _hook_eval.sh and iteration-close-reminder.sh carry the same idiom inline.
# _stdin_body.sh is NOT this file: it serves store writers whose stdin is REQUIRED and it exits 2 on an idle stdin, which a hook must
# never do (exit 2 is a blocking error for a hook).
#
#   source "$(cd "$(dirname "$0")" && pwd)/_hook_stdin.sh"
#   hook_stdin_read STDIN_JSON 8
#
# hook_stdin_read <var> <bound_s>
#   <var> receives the payload exactly as `$(cat)` would have returned it (trailing newlines stripped).
#   If EOF does not arrive inside the bound, <var> is set EMPTY, never to the partial bytes: a payload that arrived whole and one that was
#   cut off look the same from here. A WARN goes to stderr and one line to core/logs/hook-stdin-timeouts.jsonl (the Python twin's log, the
#   same keys), and the hook takes the path it already has for an empty payload.
#   It ALWAYS returns 0: a hook must fail open (guard-141), and a non-zero return would trip `set -e` or an ERR trap in the caller.
#
# <bound_s> is the caller's CEILING. It must sit STRICTLY under that hook's grant in .claude/settings.json or core/config/hook-registry.json
# (guard-1737; test_hook_stdin_bash_bound.py pins every caller). HOOK_STDIN_TIMEOUT_S can only LOWER it, so one global value cannot push a
# short-grant hook past its grant. HOOK_STDIN_TIMEOUT_LOG redirects the log line (a test seam).
#
# Where `timeout` is missing, or the host is MSYS/Cygwin (a Windows pipe read cannot be interrupted, so `timeout` bounds nothing there),
# the read is the plain `$(cat)` it replaced.

hook_stdin_read() {
    local _hsr_var=$1 _hsr_cap=$2 _hsr_tmo _hsr_payload="" _hsr_rc=0
    [[ $_hsr_cap =~ ^[1-9][0-9]{0,3}$ ]] || _hsr_cap=8     # timeout reads 0 as "no bound at all"
    _hsr_tmo=$_hsr_cap
    if [[ ${HOOK_STDIN_TIMEOUT_S:-} =~ ^[1-9][0-9]{0,3}$ ]] && (( HOOK_STDIN_TIMEOUT_S < _hsr_cap )); then
        _hsr_tmo=$HOOK_STDIN_TIMEOUT_S
    fi
    if [[ ${OSTYPE:-} != msys* && ${OSTYPE:-} != cygwin* ]] && command -v timeout >/dev/null 2>&1; then
        if _hsr_payload=$(timeout "$_hsr_tmo" cat); then _hsr_rc=0; else _hsr_rc=$?; fi
        if (( _hsr_rc != 0 )); then      # 124 = the bound fired; anything else = timeout or cat could not run
            _hsr_payload=""
            _hook_stdin_tripped "$_hsr_tmo" "$_hsr_rc"
        fi
    else
        _hsr_payload=$(cat) || _hsr_payload=""
    fi
    printf -v "$_hsr_var" '%s' "$_hsr_payload" || :
    return 0
}

# The trip: stderr WARN (hook stderr does not reach the transcript, so it is the human-terminal copy) plus the durable log line.
_hook_stdin_tripped() {   # <bound_s> <rc>
    local _hst_hook=${CLAUDE_HOOK_NAME:-${0##*/}} _hst_log=${HOOK_STDIN_TIMEOUT_LOG:-} _hst_ts="" _hst_sid=${MIND_SID:-} _hst_agent=${MIND_AGENT:-}
    echo "WARN: hook stdin did not reach EOF within ${1}s (rc=${2}, hook=${_hst_hook}) -- continuing with EMPTY input. The payload may have arrived in full but the writer never closed the pipe (guard-664 class)." >&2
    [[ -n $_hst_log ]] || _hst_log="$(cd "${BASH_SOURCE[0]%/*}/../.." 2>/dev/null && pwd)/core/logs/hook-stdin-timeouts.jsonl"
    [[ -d ${_hst_log%/*} ]] || return 0
    printf -v _hst_ts '%(%Y-%m-%dT%H:%M:%S)T' -1 2>/dev/null || _hst_ts=$(date +%Y-%m-%dT%H:%M:%S)
    # JSON by hand: each field is cut down to a safe alphabet first, so nothing below needs escaping.
    _hst_hook=${_hst_hook//[^A-Za-z0-9._-]/}
    _hst_sid=${_hst_sid//[^A-Za-z0-9._-]/}
    _hst_agent=${_hst_agent//[^A-Za-z0-9._-]/}
    if [[ -n $_hst_sid ]]; then _hst_sid="\"$_hst_sid\""; else _hst_sid=null; fi
    if [[ -n $_hst_agent ]]; then _hst_agent="\"$_hst_agent\""; else _hst_agent=null; fi
    { printf '{"ts": "%s", "timeout_s": %s, "hook": "%s", "sid": %s, "agent": %s, "reason": "stdin_no_eof_within_bound"}\n' \
        "$_hst_ts" "$1" "$_hst_hook" "$_hst_sid" "$_hst_agent" >> "$_hst_log"; } 2>/dev/null || :
    return 0
}
