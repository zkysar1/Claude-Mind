#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# Entry sentinel for hook-fire-audit () — FIRST executable line,
# bash-builtin only, fail-open. mtime of core/logs/hook-fires/bash-path-resolution-hook
# = last fire of this hook.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/bash-path-resolution-hook" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true

# PreToolUse[Bash] hook — L1 path-resolution enforcement (Bash sibling).
# Catches Bash commands that would create new top-level entries under
# governed roots (WORLD_PATH, META_PATH, bound agent dir) — the failure mode
# that path-resolution-hook.sh misses because it only fires on Write/Edit/
# MultiEdit. Canonical incident: rotate-lambda-common-pat.sh landing at
# agents/alpha/scripts/ via Bash heredoc (2026-05-21).
#
# Thin bash wrapper. The Python body lives in bash-path-resolution-hook.py
# because a heredoc on `python -` would consume stdin before json.load runs.
#
# SAFETY: fail open on ANY error. Never exits non-zero. Never emits malformed
# JSON. Empty stdout + exit 0 = "approve with no mutation" per Claude Code's
# PreToolUse hook contract.

# Resolve this script's dir ONCE. The harness invokes hooks via
# $CLAUDE_PROJECT_DIR, so "$0" is absolute and the parameter expansion below
# costs ZERO subprocesses. The cd+pwd fallback is kept verbatim for a relative
# or slash-less "$0", so resolution is unchanged in every case.
# Measured 2026-09-06 (alpha, desktop-host): `dirname` 172-752 ms and `pwd`
# 131-169 ms here, and this pair was evaluated TWICE per wrapper by 11 wrappers
# on EVERY Bash tool call.
# : leave before _paths.sh when the raw payload holds none of main()'s own fast-filter words
# (mkdir touch tee cp mv sed install dd) and no redirect (a space or an escaped newline/tab/return before >),
# and no non-ASCII byte (Python's \s matches Unicode space; bash's does not). A superset, so a deny is never
# skipped; see _hook_bash_cheap.sh. The non-ASCII class is an ASCII range because MSYS classes bytes from 0x80 up
# by Latin-1, so [^[:print:][:space:]] missed é and a no-break space on Windows (, as ).
if source "${BASH_SOURCE[0]%/*}/_hook_bash_cheap.sh" 2>/dev/null && hook_bash_cannot_fire \
    'mkdir|touch|tee|cp|mv|sed|install|dd' \
    '[[:space:]]>|\\[nrt]>' \
    '[^ -~[:cntrl:]]'; then exit 0; fi
# : ask the daemon first (5 s). Only its silent pass is taken; a refusal, an advisory, a decline or any
# failure runs the body below on the same stdin. GATES_DAEMON_ENABLED=0 turns this off. Contract: _hook_eval.sh.
if [ "${GATES_DAEMON_ENABLED:-1}" != 0 ]; then
    source "${BASH_SOURCE[0]%/*}/_hook_eval.sh" 2>/dev/null && HOOK_EVAL_MAX_TIME_S=5 hook_eval_try bash-path-resolution-hook PreToolUse && exit 0
fi
_HOOK_DIR="${0%/*}"
case "$_HOOK_DIR" in
    /*|[A-Za-z]:/*) : ;;
    "$0"|"")        _HOOK_DIR="$(cd "$(dirname "$0")" && pwd)" || exit 0 ;;
    *)              _HOOK_DIR="$(cd "$_HOOK_DIR" && pwd)" || exit 0 ;;
esac
source "$_HOOK_DIR/_paths.sh" 2>/dev/null || exit 0
source "$_HOOK_DIR/_platform.sh" 2>/dev/null || exit 0
export PROJECT_ROOT

SCRIPT_PATH="$PROJECT_ROOT/core/scripts/bash-path-resolution-hook.py"
[ -f "$SCRIPT_PATH" ] || exit 0

python3 "$SCRIPT_PATH" 2>/dev/null
exit 0
