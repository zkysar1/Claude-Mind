#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-spawn latency budget / hook. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# Entry sentinel for hook-fire-audit () — FIRST executable line,
# bash-builtin only, fail-open. mtime of core/logs/hook-fires/agent-spawn-check
# = last fire of this hook.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/agent-spawn-check" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true

# PreToolUse[Agent|Task] hook — the spawn check of  (owner item 1,
# 2026-10-15): refuse a subagent brief with no role, no deliverables list or
# no primer; refuse a fork for multi-step work unless the brief opens with
# the literal not-the-parent line.
#
# Thin bash wrapper. The Python body lives in agent-spawn-check.py because a
# heredoc on `python -` would consume stdin before json.load runs (same reason
# as bare-bash-authoring-gate.sh / bash-path-resolution-hook.sh).
#
# SAFETY: fail open on ANY error. Never exits non-zero. Never emits malformed
# JSON. Empty stdout + exit 0 = "approve with no mutation" per the PreToolUse
# hook contract (hook_helpers module docstring).

# Resolve this script's dir ONCE (the measured pattern of
# bare-bash-authoring-gate.sh — dirname/pwd cost 172-752ms on Windows and the
# pair was evaluated twice per wrapper).
_HOOK_DIR="${0%/*}"
case "$_HOOK_DIR" in
    /*|[A-Za-z]:/*) : ;;
    "$0"|"")        _HOOK_DIR="$(cd "$(dirname "$0")" && pwd)" || exit 0 ;;
    *)              _HOOK_DIR="$(cd "$_HOOK_DIR" && pwd)" || exit 0 ;;
esac
source "$_HOOK_DIR/_paths.sh" 2>/dev/null || exit 0
source "$_HOOK_DIR/_platform.sh" 2>/dev/null || exit 0
export PROJECT_ROOT

SCRIPT_PATH="$PROJECT_ROOT/core/scripts/agent-spawn-check.py"
[ -f "$SCRIPT_PATH" ] || exit 0

python3 "$SCRIPT_PATH" 2>/dev/null
exit 0
