#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-tool-call latency budget / hook. Keep local: never add MCP or remote-service indirection here.
# Entry sentinel for hook-fire-audit () — FIRST executable line,
# bash-builtin only, fail-open. mtime of core/logs/hook-fires/claimless-advisory-gate
# = last fire of this hook.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/claimless-advisory-gate" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true

# PreToolUse[Bash|Read|Grep|task|Task|Agent] ADVISORY (): a worker Body that has held no unit for a
# while after its own close or release is pointed at worker-loop Phase 1. The decision, the measured class and
# the text live in claimless-advisory-gate.py. This wrapper leaves in bash, with no interpreter start, for every
# call that cannot matter: no session id in the payload, no progress stamp and Body manifest for that session,
# or a stamp that names a claim or a resume. That is nearly every call: a Body that holds a unit reads "claim".
#
# SAFETY: fail open on ANY error. Never exits non-zero. Empty stdout + exit 0 = approve with no mutation.

_HOOK_DIR="${0%/*}"
case "$_HOOK_DIR" in
    /*|[A-Za-z]:/*) : ;;
    "$0"|"")        _HOOK_DIR="$(cd "$(dirname "$0")" && pwd)" || exit 0 ;;
    *)              _HOOK_DIR="$(cd "$_HOOK_DIR" && pwd)" || exit 0 ;;
esac

# _APD and _SDN mirror AGENTS_PARENT_DIR and SESSIONS_DIRNAME by hand (check-agents-parent-dir-sync.py).
_APD="agents"
_SDN="sessions"
_cag_session_dir() {
    local LC_ALL=C _re _sid _root _f _n=0 _d="" _ts="" _kind="" _rest=""
    # The vessel sends tool_input BEFORE session_id and its ids carry no dashes; Claude Code sends a dashed uuid
    # first. One pattern takes both, wherever the key sits.
    _re='"session_id"[[:space:]]*:[[:space:]]*"([0-9A-Fa-f]{32}|[0-9A-Fa-f]{8}(-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12})"'
    [[ $_CAG_PAYLOAD =~ $_re ]] || return 1
    _sid=${BASH_REMATCH[1]}
    _root="$_HOOK_DIR/../.."
    [ -z "$_APD" ] || _root="$_root/$_APD"
    for _f in "$_root"/*/"$_SDN/$_sid/body-progress"; do
        if [ -f "$_f" ]; then _n=$((_n + 1)); _d=${_f%/body-progress}; fi
    done
    [ "$_n" -eq 1 ] || return 1
    [ -f "$_d/body-manifest.yaml" ] || return 1
    read -r _ts _kind _rest < "$_d/body-progress" 2>/dev/null
    case $_kind in close|release) ;; *) return 1 ;; esac
    _CAG_DIR=$_d
    return 0
}

source "$_HOOK_DIR/_hook_stdin.sh" 2>/dev/null || exit 0
hook_stdin_read _CAG_PAYLOAD 8
[ -n "$_CAG_PAYLOAD" ] || exit 0
_cag_session_dir || exit 0

source "$_HOOK_DIR/_paths.sh" 2>/dev/null || exit 0
source "$_HOOK_DIR/_platform.sh" 2>/dev/null || exit 0
SCRIPT_PATH="$PROJECT_ROOT/core/scripts/claimless-advisory-gate.py"
[ -f "$SCRIPT_PATH" ] || exit 0
# _platform.sh sets MSYS_NO_PATHCONV on Windows, so python gets the converted root: it reads a /c/ path as C:\c\.
_CAG_DIR="$PROJECT_ROOT/${_CAG_DIR#"$_HOOK_DIR/../../"}"

# The gate's own stderr goes to a breakage log rather than /dev/null (as in parked-body-gate.sh): a module-load
# failure would otherwise fail open silently. A non-empty core/logs/hook-fires/claimless-advisory-gate.err marks it.
_HF_ERR="$_HOOK_DIR/../logs/hook-fires/claimless-advisory-gate.err"
[[ -z ${PYTEST_CURRENT_TEST-} ]] || _HF_ERR=/dev/null  # a test run is not a fire: no breakage log ()
CLAIMLESS_SESSION_DIR="$_CAG_DIR" python3 "$SCRIPT_PATH" <<<"$_CAG_PAYLOAD" 2>>"$_HF_ERR"
exit 0
