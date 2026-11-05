#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# Entry sentinel for hook-fire-audit () — FIRST executable line,
# bash-builtin only, fail-open. mtime of core/logs/hook-fires/parked-body-gate
# = last fire of this hook.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/parked-body-gate" 2>/dev/null ; unset _HF_DIR ; } 2>/dev/null || true

# PreToolUse[Bash|Write|Edit|MultiEdit] hook (no argument) and UserPromptSubmit
# hook (argument `stamp`) — a PARKED worker Body does no work until its park
# check runs (). The decision and its reasons live in
# parked-body-gate.py.
#
# Thin bash wrapper. The Python body lives in parked-body-gate.py because a
# heredoc on `python -` would consume stdin before json.load runs (same reason
# as silent-zero-gate.sh).
#
# SAFETY: fail open on ANY error. Never exits non-zero. Empty stdout + exit 0 =
# "approve with no mutation" per Claude Code's PreToolUse hook contract, and no
# stdout at all in `stamp` mode (a UserPromptSubmit hook's stdout joins the turn).

# Resolve this script's dir ONCE, without subprocesses when "$0" is absolute
# (the harness invokes hooks via $CLAUDE_PROJECT_DIR); same resolution as
# silent-zero-gate.sh.
_HOOK_DIR="${0%/*}"
case "$_HOOK_DIR" in
    /*|[A-Za-z]:/*) : ;;
    "$0"|"")        _HOOK_DIR="$(cd "$(dirname "$0")" && pwd)" || exit 0 ;;
    *)              _HOOK_DIR="$(cd "$_HOOK_DIR" && pwd)" || exit 0 ;;
esac

# `stamp` mode leaves here, before _paths.sh and Python, for a prompt that cannot
# be an operator command: only "/<command>" or the "<command-message>" frame,
# after optional whitespace, is stamped (parked-body-gate.py _OPERATOR_PROMPT),
# and nearly every prompt is neither: for those, the shared start-up work and a
# Python start were pure cost (about 50 ms on a Linux box, much more where process
# starts are slow; 10 ms after this, measured 2026-11-04). The test is loose on purpose:
# a first character it cannot rule out (a JSON escape, anything not a letter, digit
# or punctuation) goes on to Python, which decides. The payload is read once, with
# the shared bound, so Python then gets it from the here-string below.
_STAMP_READ=""
if [ "${1:-}" = stamp ]; then
    source "$_HOOK_DIR/_hook_stdin.sh" 2>/dev/null && _STAMP_READ=1
fi
if [ -n "$_STAMP_READ" ]; then
    hook_stdin_read _STAMP_PAYLOAD 8
    [ -n "$_STAMP_PAYLOAD" ] || exit 0
    _STAMP_RE='"prompt"[[:space:]]*:[[:space:]]*"([[:space:]]|\\[nrt])*(.)'
    # Byte-wise, so a non-ASCII first byte matches neither class below and goes on:
    # Python's \s takes a raw no-break space, which bash's [[:space:]] did not
    # (measured on glibc, test_an_unescaped_non_ascii_lead_still_reaches_the_python_check).
    _STAMP_LC=${LC_ALL-}
    LC_ALL=C
    if [[ $_STAMP_PAYLOAD =~ $_STAMP_RE ]]; then
        case ${BASH_REMATCH[2]} in
            /|'\') ;;
            '<') [[ $_STAMP_PAYLOAD == *'<command-message>'* ]] || exit 0 ;;
            [[:alnum:][:punct:]]) exit 0 ;;
        esac
    fi
    LC_ALL=$_STAMP_LC
fi

source "$_HOOK_DIR/_paths.sh" 2>/dev/null || exit 0
source "$_HOOK_DIR/_platform.sh" 2>/dev/null || exit 0
export PROJECT_ROOT

SCRIPT_PATH="$PROJECT_ROOT/core/scripts/parked-body-gate.py"
[ -f "$SCRIPT_PATH" ] || exit 0

# The gate's own stderr goes to a breakage log rather than /dev/null (as in
# silent-zero-gate.sh, ): a module-load failure would otherwise fail
# open silently. A non-empty core/logs/hook-fires/parked-body-gate.err marks a
# broken gate.
if [ -n "$_STAMP_READ" ]; then
    python3 "$SCRIPT_PATH" "$@" <<<"$_STAMP_PAYLOAD" 2>>"$PROJECT_ROOT/core/logs/hook-fires/parked-body-gate.err"
else
    python3 "$SCRIPT_PATH" "$@" 2>>"$PROJECT_ROOT/core/logs/hook-fires/parked-body-gate.err"
fi
exit 0
