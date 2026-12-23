#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-tool-call latency budget / hook critical path. Keep local: never add MCP or remote-service indirection here.
# Entry sentinel for hook-fire-audit () — FIRST executable line,
# bash-builtin only, fail-open. mtime of core/logs/hook-fires/helper-wall-gate
# = last fire of this hook.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/helper-wall-gate" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true

# PreToolUse[Bash] hook — ADVISORY to a helper sub-agent that has run long while the Body that started it waits.
# The measured class, the wall and the text: helper-wall-gate.py.
#
# Thin bash wrapper. The Python body lives in helper-wall-gate.py because a heredoc on `python -` would consume
# stdin before json.load runs.
#
# SAFETY: fail open on ANY error. Never exits non-zero. Never emits malformed JSON. Empty stdout + exit 0 =
# "approve with no mutation" per the PreToolUse hook contract. NEVER propagate the python rc (guard-591).

# Leave before python when the raw payload has no agent_id: the harness sends it only on a helper's own calls, so
# this is a Body's own call (see _hook_bash_cheap.sh for why the raw text is enough). The registry declares the same
# needle, so behind the dispatcher this wrapper is not even started for such a call.
if source "${BASH_SOURCE[0]%/*}/_hook_bash_cheap.sh" 2>/dev/null && hook_bash_cannot_fire '"agent_id"'; then exit 0; fi

_HOOK_DIR="${0%/*}"
case "$_HOOK_DIR" in
    /*|[A-Za-z]:/*) : ;;
    "$0"|"")        _HOOK_DIR="$(cd "$(dirname "$0")" && pwd)" || exit 0 ;;
    *)              _HOOK_DIR="$(cd "$_HOOK_DIR" && pwd)" || exit 0 ;;
esac
SCRIPT_PATH="$_HOOK_DIR/helper-wall-gate.py"
[ -f "$SCRIPT_PATH" ] || exit 0

python3 "$SCRIPT_PATH" 2>/dev/null
exit 0
