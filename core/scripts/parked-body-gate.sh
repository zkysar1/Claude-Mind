#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# Entry sentinel for hook-fire-audit () — FIRST executable line,
# bash-builtin only, fail-open. mtime of core/logs/hook-fires/parked-body-gate
# = last fire of this hook.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/parked-body-gate" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true
# Launch ledger (): the UserPromptSubmit firing is the `stamp` call. A bare call is a dispatcher child, which the dispatcher's ledger counts.
{ [[ ${1-} == stamp ]] && source "${BASH_SOURCE[0]%/*}/_hook_launch_count.sh" && hook_launch_count UserPromptSubmit parked-body-gate; } 2>/dev/null || true

# PreToolUse[Bash|Write|Edit|MultiEdit] hook (no argument) and UserPromptSubmit
# hook (argument `stamp`) — a PARKED worker Body does no work until its park
# check runs (). The decision and its reasons live in
# parked-body-gate.py. Both modes leave here, in bash, for the calls that cannot
# matter (below), and hand every other call to that file.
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

# The PreToolUse call (no argument) leaves here, before _paths.sh and Python, when this session's Body manifest cannot read parked.
# Python approves (empty stdout, exit 0) for every session whose manifest is absent or whose body_state is not "parked", which is nearly
# every call, and the manifest is a few lines on disk: bash reads it, so the call neither sources the path library nor starts an
# interpreter (: a median 43.1 ms a call before and 5.2 ms after, 300 interleaved calls each on a bound worker session, measured
# 2026-11-24). It only ever APPROVES, and only on what it positively recognises. Everything else is handed to Python, the authority, with the same bytes: a parked manifest, two manifests for one
# session, no binding, a payload whose first key is not a uuid session_id, a file of any shape this does not read. The payload is read
# with the shared bound, as the `stamp` mode below reads its prompt. _APD and _SDN mirror AGENTS_PARENT_DIR and SESSIONS_DIRNAME by
# hand (check-agents-parent-dir-sync.py).
_APD="agents"
_SDN="sessions"
_pbg_unparked() {
    local LC_ALL=C _re _sid _root _f _n=0 _mf="" _line _i=0 _ns=0 _st=""
    _re='^[[:space:]]*\{[[:space:]]*"session_id"[[:space:]]*:[[:space:]]*"([0-9A-Fa-f]{8}(-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12})"'
    [[ ${_PBG_PAYLOAD:0:200} =~ $_re ]] || return 1
    _sid=${BASH_REMATCH[1]}
    _root="$_HOOK_DIR/../.."
    [ -z "$_APD" ] || _root="$_root/$_APD"
    # Bound under exactly one agent dir: that is what shows the layout above is the one this session lives in.
    for _f in "$_root"/*/"$_SDN/$_sid/binding.yaml"; do
        [ -f "$_f" ] && _n=$((_n + 1))
    done
    [ "$_n" -eq 1 ] || return 1
    _n=0
    for _f in "$_root"/*/"$_SDN/$_sid/body-manifest.yaml"; do
        if [ -f "$_f" ]; then _n=$((_n + 1)); _mf=$_f; fi
    done
    [ "$_n" -le 1 ] || return 1
    [ "$_n" -eq 0 ] && return 0      # no Body manifest for this session: not a parked Body
    while IFS= read -r _line || [ -n "$_line" ]; do
        (( ++_i > 64 )) && return 1
        _line=${_line%$'\r'}    # CRLF line ends (a manifest written on Windows) read the same as LF
        case $_line in
            body_state:*) _ns=$((_ns + 1)); _st=$_line ;;
        esac
    done 2>/dev/null < "$_mf" || return 1
    [ "$_ns" -eq 1 ] || return 1
    case $_st in
        "body_state: 'active'"|"body_state: active") return 0 ;;
    esac
    return 1
}

# `stamp` mode leaves here, before _paths.sh and Python, for a prompt that cannot
# be an operator command: only "/<command>" or the "<command-message>" frame,
# after optional whitespace, is stamped (parked-body-gate.py _OPERATOR_PROMPT),
# and nearly every prompt is neither: for those, the shared start-up work and a
# Python start were pure cost (about 50 ms on a Linux box, much more where process
# starts are slow; 10 ms after this, measured 2026-11-04). The test is loose on purpose:
# a first character it cannot rule out (a JSON escape, anything not a letter, digit
# or punctuation) goes on to Python, which decides. The payload is read once, with
# the shared bound, so Python then gets it from the here-string below.
_PBG_READ=""
if [ -z "${1:-}" ] || [ "${1:-}" = stamp ]; then
    source "$_HOOK_DIR/_hook_stdin.sh" 2>/dev/null && _PBG_READ=1
fi
if [ -n "$_PBG_READ" ]; then
    hook_stdin_read _PBG_PAYLOAD 8
    [ -n "$_PBG_PAYLOAD" ] || exit 0
    if [ -z "${1:-}" ] && _pbg_unparked; then exit 0; fi
fi
if [ -n "$_PBG_READ" ] && [ "${1:-}" = stamp ]; then
    _STAMP_RE='"prompt"[[:space:]]*:[[:space:]]*"([[:space:]]|\\[nrt])*(.)'
    # Byte-wise, so a non-ASCII first byte matches neither class below and goes on:
    # Python's \s takes a raw no-break space, which bash's [[:space:]] did not
    # (measured on glibc, test_an_unescaped_non_ascii_lead_still_reaches_the_python_check).
    _STAMP_LC=${LC_ALL-}
    LC_ALL=C
    if [[ $_PBG_PAYLOAD =~ $_STAMP_RE ]]; then
        case ${BASH_REMATCH[2]} in
            /|'\') ;;
            '<') [[ $_PBG_PAYLOAD == *'<command-message>'* ]] || exit 0 ;;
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
_HF_ERR="$PROJECT_ROOT/core/logs/hook-fires/parked-body-gate.err"
[[ -z ${PYTEST_CURRENT_TEST-} ]] || _HF_ERR=/dev/null  # a test run is not a fire: no breakage log ()
if [ -n "$_PBG_READ" ]; then
    python3 "$SCRIPT_PATH" "$@" <<<"$_PBG_PAYLOAD" 2>>"$_HF_ERR"
else
    python3 "$SCRIPT_PATH" "$@" 2>>"$_HF_ERR"
fi
exit 0
