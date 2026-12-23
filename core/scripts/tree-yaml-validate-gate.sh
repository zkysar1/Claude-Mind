#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- PreToolUse hook critical path; keep local, no remote/MCP indirection.
# Entry sentinel for hook-fire-audit ().
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/tree-yaml-validate-gate" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true

# PreToolUse[Write|Edit|MultiEdit] hook -- knowledge-tree YAML parse-validation ().
# Thin bash wrapper; Python body in tree-yaml-validate-gate.py (a heredoc on
# `python -` would consume stdin before json.load can read the hook payload).
# SAFETY: fail open on ANY error. Never exits non-zero. Empty stdout + exit 0 =
# approve. Structured JSON on stdout = deny (per the PreToolUse contract).
# : ask the daemon first (5 s). Only its silent pass is taken; a refusal, an advisory, a decline or any
# failure runs the body below on the same stdin. GATES_DAEMON_ENABLED=0 turns this off. Contract: _hook_eval.sh.
if [ "${GATES_DAEMON_ENABLED:-1}" != 0 ]; then
    source "${BASH_SOURCE[0]%/*}/_hook_eval.sh" 2>/dev/null && HOOK_EVAL_MAX_TIME_S=5 hook_eval_try tree-yaml-validate-gate PreToolUse && exit 0
fi
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh" 2>/dev/null || exit 0
source "$(cd "$(dirname "$0")" && pwd)/_platform.sh" 2>/dev/null || exit 0
export PROJECT_ROOT

SCRIPT_PATH="$PROJECT_ROOT/core/scripts/tree-yaml-validate-gate.py"
[ -f "$SCRIPT_PATH" ] || exit 0

python3 "$SCRIPT_PATH" 2>/dev/null
exit 0
