#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path.
# Hook fire-audit sentinel
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/post-recovery-edit-gate" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true

# PreToolUse[Write|Edit|MultiEdit] gate -- refuses framework edits when the
# bound agent is in (state=IDLE, mode=autonomous). Mirrors marker-placement-gate.sh.
#
# SAFETY: fail open (exit 0) on ANY internal error so this gate cannot brick Edit/Write.
# : ask the daemon first (5 s). Only its silent pass is taken; a refusal, an advisory, a decline or any
# failure runs the body below on the same stdin. GATES_DAEMON_ENABLED=0 turns this off. Contract: _hook_eval.sh.
if [ "${GATES_DAEMON_ENABLED:-1}" != 0 ]; then
    source "${BASH_SOURCE[0]%/*}/_hook_eval.sh" 2>/dev/null && HOOK_EVAL_MAX_TIME_S=5 hook_eval_try post-recovery-edit-gate PreToolUse && exit 0
fi
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh" 2>/dev/null || exit 0
source "$(cd "$(dirname "$0")" && pwd)/_platform.sh" 2>/dev/null || exit 0
export PROJECT_ROOT

SCRIPT_PATH="$PROJECT_ROOT/core/scripts/post-recovery-edit-gate.py"
[ -f "$SCRIPT_PATH" ] || exit 0

python3 "$SCRIPT_PATH" 2>/dev/null
exit 0
