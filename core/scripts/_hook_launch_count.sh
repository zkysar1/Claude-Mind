#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# _hook_launch_count.sh -- count one firing of a session-level hook script in the launch ledger ().
#
# The launch ledger (hook_dispatch._count_launch) counts the hooks that run on a tool call: one byte per call in
# core/logs/hook-launches/<day>/<pre|post>.<n>.<tool>. The nine hook scripts on the other events (SessionStart, PreCompact,
# UserPromptSubmit, UserPromptExpansion, Stop, StopFailure) never pass through the dispatcher, so no 30-day count of them existed.
# This file counts them in the same ledger and the same name shape, one byte per firing:
#
#   core/logs/hook-launches/<day>/<Event>.1.<script>      <Event> = the harness's event name, <script> = the file name without .sh
#
# A hook script runs it as its FIRST executable line, before `set -e` and before anything that can fail, so a firing that later
# crashes, exits non-zero or outruns its grant is still in the count. The count says the script STARTED and nothing about what it
# decided (guard-5298). A firing the harness kills before bash starts the script writes nothing, so a count is a minimum.
#
#   { source "${BASH_SOURCE[0]%/*}/_hook_launch_count.sh" && hook_launch_count Stop stop-hook; } 2>/dev/null || true
#
# hook_launch_count <Event> <script>
#   FAIL-OPEN (guard-141): prints nothing, always returns 0, sets no option in the caller. An unwritable ledger loses the byte, never the hook.
#   NO NEW PROCESS: every call but the first of a day is bash builtins (printf's %(..)T for the day, [[ -d ]], an appending redirect);
#   the first call of a day runs one `mkdir`, and a bash without %(..)T runs `date`. The day is the process's local time, as in the
#   dispatcher (settings.json sets TZ=UTC).
#   A TEST RUN IS NOT A FIRING: under pytest (PYTEST_CURRENT_TEST set) it counts nothing. Tests run the real hook scripts, and a byte a
#   test wrote would read as a hook that fired; a test that checks this file unsets the variable for its child.
#   The ledger is the one of the checkout the HELPER sits in (core/scripts/../logs), as the hook-fires sentinels are. Readers:
#   hook_dispatch_log.py (`launches.session_hooks`); test_hook_launch_count.py pins every caller against settings-hooks-required.json.
hook_launch_count() {
    [[ -z ${PYTEST_CURRENT_TEST-} ]] || return 0
    local _hlc_day _hlc_dir
    { printf -v _hlc_day '%(%Y-%m-%d)T' -1; } 2>/dev/null || _hlc_day=$(date +%Y-%m-%d 2>/dev/null) || return 0
    _hlc_dir="${BASH_SOURCE[0]%/*}/../logs/hook-launches/$_hlc_day"
    [[ -d $_hlc_dir ]] || mkdir -p "$_hlc_dir" 2>/dev/null || return 0
    { printf . >>"$_hlc_dir/$1.1.$2"; } 2>/dev/null
    return 0
}
