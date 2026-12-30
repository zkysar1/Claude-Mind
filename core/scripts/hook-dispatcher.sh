#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-tool-call latency budget / hook critical path. Keep local: never add MCP or remote-service indirection here.
# hook-dispatcher.sh -- the one PreToolUse or PostToolUse slot that runs every registered hook for the call itself.
# Usage (settings.json): bash "$CLAUDE_PROJECT_DIR"/core/scripts/hook-dispatcher.sh pre|post
# Why one slot, what it folds and how: core/config/conventions/hook-dispatcher.md. The engine is hook_dispatch.py. It is
# started through hook-dispatch-entry.py, which imports it, so the interpreter runs its cached bytecode.
# The interpreter starts with -S (no site import): the engine needs only the standard library and this is the per-call path.
set -uo pipefail
_dir="${BASH_SOURCE[0]%/*}"
[ "$_dir" = "${BASH_SOURCE[0]}" ] && _dir=.
_entry="$_dir/hook-dispatch-entry.py"
_note=
case "${OSTYPE:-}" in
    msys*|cygwin*)
        # The interpreter is a native program. With the shell's path conversion off (MSYS_NO_PATHCONV inherited: _platform.sh
        # exports it) it is handed /c/... as written, cannot open it and exits 2, which blocks the tool call. So this
        # script's folder is named in drive form, the form the conversion gives, where /c/ is that drive.
        case "$_dir" in
            /[A-Za-z]/*)
                _drive=${_dir:1:1}
                [ "/$_drive/" -ef "$_drive:/" ] && { _dir="${_drive^^}:${_dir:2}"; _entry="$_dir/hook-dispatch-entry.py"; } ;;
        esac
        # `py -3` is a launcher process that then starts the interpreter. The engine notes which interpreter that was
        # (core/logs/hook-dispatcher-python: the time in epoch seconds, a tab, the absolute path), and for a day a call
        # starts that interpreter itself. Always an absolute path (guard-5772). With no note, an old or unreadable one, or
        # a path the shell does not call runnable, the launcher runs as before and the engine writes the note again.
        _at= _py=
        { IFS=$'\t' read -r _at _py < "$_dir/../logs/hook-dispatcher-python"; } 2>/dev/null || true
        case "$_at" in ''|*[!0-9]*|???????????*) _py= ;; esac
        case "$_py" in [A-Za-z]:/*) ;; *) _py= ;; esac
        if [ -n "$_py" ] && [ -f "$_entry" ] && printf -v _now '%(%s)T' -1 2>/dev/null \
            && [ $((_now - 10#$_at)) -ge 0 ] && [ $((_now - 10#$_at)) -lt 86400 ] && [ -x "$_py" ]; then
            # A noted interpreter that cannot be started (a folder, a damaged or an empty file) must not end this script,
            # which for an empty file would be exit 0 with nothing run: execfail lets it go on to the launcher.
            shopt -s execfail
            exec "$_py" -S "$_entry" "$@"
        fi
        _note=--note-python
        ;;
esac
# A tree caught between two versions (this script new, the entry not there yet) runs the engine file itself, as before.
[ -f "$_entry" ] || { _entry="$_dir/hook_dispatch.py"; _note=; }
source "$_dir/_python_launcher.sh" 2>/dev/null || { echo "hook-dispatcher: _python_launcher.sh not found next to this script -- NO hook ran for this call" >&2; exit 1; }
rt_python_launcher_into PYLAUNCH || PYLAUNCH=python3
exec $PYLAUNCH -S "$_entry" $_note "$@"
