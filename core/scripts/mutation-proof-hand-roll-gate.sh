#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook critical path. Keep local: never add MCP or remote-service indirection here.
# Entry sentinel for hook-fire-audit () — FIRST executable line,
# bash-builtin only, fail-open. mtime of core/logs/hook-fires/mutation-proof-hand-roll-gate
# = last fire of this hook.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/mutation-proof-hand-roll-gate" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true

# PreToolUse[Bash] hook — ADVISORY for the hand-rolled mutation-proof shape
# (, closing a four-artifact honor-system cluster at the tool layer
# after four recurrences across three agents).
#
# Thin bash wrapper. The Python body lives in
# mutation-proof-hand-roll-gate.py because a heredoc on `python -` would
# consume stdin before json.load runs.
#
# SAFETY: fail open on ANY error. Never exits non-zero. Never emits malformed
# JSON. Empty stdout + exit 0 = "approve with no mutation" per Claude Code's
# PreToolUse hook contract. NEVER propagate the python rc (guard-591).

# : leave before _paths.sh when the raw payload lacks cp or stash (every _BACKUP alternative is a cp or git stash).
# A superset, so a finding is never skipped; see _hook_bash_cheap.sh.
if source "${BASH_SOURCE[0]%/*}/_hook_bash_cheap.sh" 2>/dev/null && hook_bash_cannot_fire 'cp|stash'; then exit 0; fi

# : ask the daemon first (5 s). Only its silent pass is taken; a refusal, an advisory, a decline or any
# failure runs the body below on the same stdin. GATES_DAEMON_ENABLED=0 turns this off. Contract: _hook_eval.sh.
if [ "${GATES_DAEMON_ENABLED:-1}" != 0 ]; then
    source "${BASH_SOURCE[0]%/*}/_hook_eval.sh" 2>/dev/null && HOOK_EVAL_MAX_TIME_S=5 hook_eval_try mutation-proof-hand-roll-gate PreToolUse && exit 0
fi

source "$(cd "$(dirname "$0")" && pwd)/_paths.sh" 2>/dev/null || exit 0
source "$(cd "$(dirname "$0")" && pwd)/_platform.sh" 2>/dev/null || exit 0
export PROJECT_ROOT

SCRIPT_PATH="$PROJECT_ROOT/core/scripts/mutation-proof-hand-roll-gate.py"
[ -f "$SCRIPT_PATH" ] || exit 0

python3 "$SCRIPT_PATH" 2>/dev/null
exit 0
