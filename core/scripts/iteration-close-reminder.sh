#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# PostToolUse[Bash] hook — iteration-close loop-continuity reminder.
#
# Thin bash wrapper. The Python body lives in iteration-close-reminder.py
# because a heredoc on `python -` would consume stdin before
# json.load(sys.stdin) runs — same pattern as bash-agent-inject.sh.
#
# Fires AFTER iteration-close.sh --phase productivity-check OR
# recurring-close.sh completes, injecting a <system-reminder> into the
# model's context that commands Skill(aspirations) args='loop' as the next
# tool call. See iteration-close-reminder.py for full rationale.
#
# SAFETY: fail open on ANY error. Never exits non-zero. Never emits malformed
# JSON. Empty stdout + exit 0 = "no additional context injected" per Claude
# Code's PostToolUse hook contract.

# Fast path ( u11). The body's first gate is that the Bash command invokes iteration-close.sh or recurring-close.sh, and a
# JSON string can spell those names only by writing them or through a \u escape (they hold no character that has any other escape).
# So a payload with neither the names nor a \u in its text cannot pass that gate: it is read and turned away here in about 3 ms where the
# interpreter took 39, and the body never starts. Anything else (3.0% of Bash calls in this box's transcripts: 1.5% name a close
# script in the command, which includes a grep for it, and 1.5% only in the output) goes down the unchanged path below with stdin put
# back byte for byte (the sentinel keeps the trailing newlines). The read is bounded as the body's is
# (ITERATION_CLOSE_REMINDER_STDIN_TIMEOUT_S, default 10 s; 's 343 h orphan, rb-1568): `timeout N cat`, the idiom of
# _hook_eval.sh, and a bound that fires ends the hook quietly, as the body does on its own timeout. The bound has to sit HERE: this read
# comes before the body, so the body's own bounded read cannot reach a `cat` that is already blocked. Where `timeout` is missing, or the
# host is MSYS/Cygwin (a Windows pipe read cannot be interrupted, so `timeout` bounds nothing there), or `timeout` cannot run `cat`,
# nothing is read here and the call goes down the unchanged path. Under the hook dispatcher an MSYS/Cygwin host reads here as well: the
# dispatcher closes each child's stdin after the payload and says so in HOOK_DISPATCHER_STDIN_EOF=1 (). stderr goes to
# /dev/null first so a NUL byte in the payload (bash warns on it) stays as silent as the body's stderr was. Pinned by
# test_post_bash_hooks_fast_path.py.
exec 2>/dev/null
_icr_os=${OSTYPE:-}
[ "${HOOK_DISPATCHER_STDIN_EOF:-}" = 1 ] && _icr_os=dispatched
case "$_icr_os" in
    msys*|cygwin*) ;;
    *)
        _icr_tmo=${ITERATION_CLOSE_REMINDER_STDIN_TIMEOUT_S:-10}
        [[ $_icr_tmo =~ ^[1-9][0-9]*$ ]] || _icr_tmo=10  # timeout reads 0 as "no bound at all"
        _icr_payload=$(timeout "$_icr_tmo" cat; printf 'x%03d' "$?")
        _icr_rc=${_icr_payload: -3}
        _icr_payload=${_icr_payload%x???}
        case $_icr_rc in
            000)
                case $_icr_payload in
                    *iteration-close.sh*|*recurring-close.sh*|*'\u'*) ;;
                    *) exit 0 ;;
                esac
                exec 0< <(printf '%s' "$_icr_payload") ;;
            124) exit 0 ;;
        esac
        unset _icr_payload _icr_rc _icr_tmo ;;
esac
unset _icr_os

# Source _paths.sh + _platform.sh: required on Windows so `python3` resolves
# to core/scripts/.python-shim/python3 (dispatches to `py`) AND so PROJECT_ROOT
# is in cygpath (C:/...) form. All other hooks in this repo follow the same
# two-source pattern. Do not "simplify" by removing either source.
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh" 2>/dev/null || exit 0
source "$(cd "$(dirname "$0")" && pwd)/_platform.sh" 2>/dev/null || exit 0
export PROJECT_ROOT

SCRIPT_PATH="$PROJECT_ROOT/core/scripts/iteration-close-reminder.py"
[ -f "$SCRIPT_PATH" ] || exit 0

python3 "$SCRIPT_PATH" 2>/dev/null
exit 0
