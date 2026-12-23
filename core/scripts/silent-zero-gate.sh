#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# Entry sentinel for hook-fire-audit () — FIRST executable line,
# bash-builtin only, fail-open. mtime of core/logs/hook-fires/silent-zero-gate
# = last fire of this hook.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/silent-zero-gate" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true

# PreToolUse[Bash] hook — Layer A of the silent-zero defense (goal ).
# Refuses `<framework wrapper> | parse(read() or '[]')` pipelines, which score a
# FAILED call as a legitimate zero because stdout is empty either way and the
# exit status is never read. The predicate lives in _silent_zero_predicate.py
# (single source of truth, shared with the Layer C audit).
#
# Thin bash wrapper. The Python body lives in silent-zero-gate.py because a
# heredoc on `python -` would consume stdin before json.load runs (same reason
# as bash-path-resolution-hook.sh and gradle-tests-gate.sh).
#
# SAFETY: fail open on ANY error. Never exits non-zero. Never emits malformed
# JSON. Empty stdout + exit 0 = "approve with no mutation" per Claude Code's
# PreToolUse hook contract.

# : leave before _paths.sh when the raw payload lacks the token every deny path needs: a pipe into a counter or a python -c parser, or a non-ASCII byte (python's \s matches Unicode space); both forms need one.
# A superset, so a deny is never skipped; see _hook_bash_cheap.sh. The non-ASCII class is an ASCII range because MSYS
# calls byte 0xA0 a space and 0xC2 printable, so [^[:print:][:space:]] never saw a no-break space on Windows ().
if source "${BASH_SOURCE[0]%/*}/_hook_bash_cheap.sh" 2>/dev/null && hook_bash_cannot_fire '\|([[:space:]]|\\[tnr])*(grep|wc|jq|py|python)' '[^ -~[:cntrl:]]'; then exit 0; fi

# : ask the daemon first (5 s). Only its silent pass is taken; a refusal, an advisory, a decline or any
# failure runs the body below on the same stdin. GATES_DAEMON_ENABLED=0 turns this off. Contract: _hook_eval.sh.
if [ "${GATES_DAEMON_ENABLED:-1}" != 0 ]; then
    source "${BASH_SOURCE[0]%/*}/_hook_eval.sh" 2>/dev/null && HOOK_EVAL_MAX_TIME_S=5 hook_eval_try silent-zero-gate PreToolUse && exit 0
fi

# Resolve this script's dir ONCE. The harness invokes hooks via
# $CLAUDE_PROJECT_DIR, so "$0" is absolute and the parameter expansion below
# costs ZERO subprocesses. The cd+pwd fallback is kept verbatim for a relative
# or slash-less "$0", so resolution is unchanged in every case.
# Measured 2026-09-06 (alpha, desktop-host): `dirname` 172-752 ms and `pwd`
# 131-169 ms here, and this pair was evaluated TWICE per wrapper by 11 wrappers
# on EVERY Bash tool call.
_HOOK_DIR="${0%/*}"
case "$_HOOK_DIR" in
    /*|[A-Za-z]:/*) : ;;
    "$0"|"")        _HOOK_DIR="$(cd "$(dirname "$0")" && pwd)" || exit 0 ;;
    *)              _HOOK_DIR="$(cd "$_HOOK_DIR" && pwd)" || exit 0 ;;
esac
source "$_HOOK_DIR/_paths.sh" 2>/dev/null || exit 0
source "$_HOOK_DIR/_platform.sh" 2>/dev/null || exit 0
export PROJECT_ROOT

SCRIPT_PATH="$PROJECT_ROOT/core/scripts/silent-zero-gate.py"
[ -f "$SCRIPT_PATH" ] || exit 0

# D3 (): capture the gate's OWN stderr to a breakage log instead of
# discarding it. A module-load failure (e.g. a renamed import) escapes
# silent-zero-gate.py's in-main try/except and would otherwise vanish into
# /dev/null while `exit 0` fails open -- a dead gate that silently approves and
# reports nothing. stdout (the hook decision channel) is untouched, so the
# PreToolUse contract and the fail-open exit are unchanged; a non-empty
# core/logs/hook-fires/silent-zero-gate.err now marks a broken gate.
_HF_ERR="$PROJECT_ROOT/core/logs/hook-fires/silent-zero-gate.err"
[[ -z ${PYTEST_CURRENT_TEST-} ]] || _HF_ERR=/dev/null  # a test run is not a fire: no breakage log ()
python3 "$SCRIPT_PATH" 2>>"$_HF_ERR"
exit 0
