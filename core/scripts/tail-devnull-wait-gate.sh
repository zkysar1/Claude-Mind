#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# Entry sentinel for hook-fire-audit () — FIRST executable line,
# bash-builtin only, fail-open. mtime of core/logs/hook-fires/tail-devnull-wait-gate
# = last fire of this hook.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/tail-devnull-wait-gate" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true

# PreToolUse[Bash] hook (rb-101849; owner go-ahead in chat 2026-11-22). Refuses `tail -f /dev/null` used as a
# wait on a Windows box: a hard kill of its wrapper leaves that tail running with no parent, forever (200 piled
# up on the owner desktop). `tail --pid=PID -f /dev/null` and every non-Windows box are allowed. The test lives in
# _tail_devnull_wait_predicate.py (single source of truth).
#
# Thin bash wrapper. The Python body lives in tail-devnull-wait-gate.py because a
# heredoc on `python -` would consume stdin before json.load runs (same reason
# as silent-zero-gate.sh and bash-path-resolution-hook.sh).
#
# SAFETY: fail open on ANY error. Never exits non-zero. Never emits malformed
# JSON. Empty stdout + exit 0 = "approve with no mutation" per Claude Code's
# PreToolUse hook contract.

# Leave before _paths.sh when the raw payload lacks `tail` followed by `/dev/null` (the deny needs both).
# A superset, so a finding is never skipped; see _hook_bash_cheap.sh.
if source "${BASH_SOURCE[0]%/*}/_hook_bash_cheap.sh" 2>/dev/null && hook_bash_cannot_fire 'tail.*/dev/null'; then exit 0; fi

# Resolve this script's dir ONCE, without a subprocess (see silent-zero-gate.sh for
# the measured per-call cost of `dirname`/`pwd` on every Bash call).
_HOOK_DIR="${0%/*}"
case "$_HOOK_DIR" in
    /*|[A-Za-z]:/*) : ;;
    "$0"|"")        _HOOK_DIR="$(cd "$(dirname "$0")" && pwd)" || exit 0 ;;
    *)              _HOOK_DIR="$(cd "$_HOOK_DIR" && pwd)" || exit 0 ;;
esac
# _paths.sh supplies PROJECT_ROOT, which locates the .py body and the breakage log.
source "$_HOOK_DIR/_paths.sh" 2>/dev/null || exit 0
source "$_HOOK_DIR/_platform.sh" 2>/dev/null || exit 0
export PROJECT_ROOT

SCRIPT_PATH="$PROJECT_ROOT/core/scripts/tail-devnull-wait-gate.py"
[ -f "$SCRIPT_PATH" ] || exit 0

# Capture the gate's OWN stderr to a breakage log instead of discarding it (D3, ): a module-load
# failure escapes the in-main try/except and would otherwise vanish while `exit 0` fails open. stdout (the hook
# decision channel) is untouched; a non-empty core/logs/hook-fires/tail-devnull-wait-gate.err marks a broken gate.
_HF_ERR="$PROJECT_ROOT/core/logs/hook-fires/tail-devnull-wait-gate.err"
[[ -z ${PYTEST_CURRENT_TEST-} ]] || _HF_ERR=/dev/null  # a test run is not a fire: no breakage log ()
python3 "$SCRIPT_PATH" 2>>"$_HF_ERR"
exit 0
