#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# Entry sentinel for hook-fire-audit () — FIRST executable line,
# bash-builtin only, fail-open. mtime of core/logs/hook-fires/session-manifest-write-gate-hook
# = last fire of this hook.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/session-manifest-write-gate-hook" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true

# PreToolUse[Write|Edit|MultiEdit] hook adapter — session-manifest-write-gate.
#
# Thin bash wrapper. The Python body lives in
# session-manifest-write-gate-hook.py because a heredoc on `python -` would
# consume stdin before json.load(sys.stdin) runs.
#
# SAFETY: fail open on ANY error. Never exits non-zero. Never emits malformed
# JSON. Empty stdout + exit 0 = "approve with no mutation" per Claude Code's
# PreToolUse hook contract.
#
# Source _paths.sh + _platform.sh: required on Windows so `python3` resolves
# to core/scripts/.python-shim/python3 (dispatches to `py`) AND so PROJECT_ROOT
# is in cygpath (C:/...) form. All other hooks in this repo follow the same
# two-source pattern — do not "simplify" by removing either source.
# : ask the daemon first (5 s). Only its silent pass is taken; a refusal, an advisory, a decline or any
# failure runs the body below on the same stdin. GATES_DAEMON_ENABLED=0 turns this off. Contract: _hook_eval.sh.
if [ "${GATES_DAEMON_ENABLED:-1}" != 0 ]; then
    source "${BASH_SOURCE[0]%/*}/_hook_eval.sh" 2>/dev/null && HOOK_EVAL_MAX_TIME_S=5 hook_eval_try session-manifest-write-gate-hook PreToolUse && exit 0
fi
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh" 2>/dev/null || exit 0
source "$(cd "$(dirname "$0")" && pwd)/_platform.sh" 2>/dev/null || exit 0
export PROJECT_ROOT

SCRIPT_PATH="$PROJECT_ROOT/core/scripts/session-manifest-write-gate-hook.py"
[ -f "$SCRIPT_PATH" ] || exit 0

python3 "$SCRIPT_PATH" 2>/dev/null
exit 0
