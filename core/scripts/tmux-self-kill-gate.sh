#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# Entry sentinel for hook-fire-audit () — FIRST executable line,
# bash-builtin only, fail-open. mtime of core/logs/hook-fires/tmux-self-kill-gate
# = last fire of this hook.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/tmux-self-kill-gate" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true

# PreToolUse[Bash] hook — Layer A of the tmux-self-kill defense ().
# refuse tmux kill-server/kill-session and pkill/killall tmux unless the command names its own server with -L or -S: a bare one ends the tmux server the agent itself runs in
# Layer B is the refusal text itself (no always-loaded rule file: the hot-path budget may
# not grow); tmux-self-kill-audit.py is the Layer C detective over the committed corpus.
#
# Thin bash wrapper. The Python body lives in tmux-self-kill-gate.py because a heredoc
# on `python -` would consume stdin before json.load runs (same reason as
# bash-path-resolution-hook.sh and bare-bash-authoring-gate.sh).
#
# SAFETY: fail open on ANY error. Never exits non-zero. Never emits malformed
# JSON. Empty stdout + exit 0 = "approve with no mutation" per Claude Code's
# PreToolUse hook contract.

# Leave before python when the raw payload never mentions tmux: the predicate cannot fire without it (see
# _hook_bash_cheap.sh for why the raw text is enough). The registry declares the same needle, so behind the
# dispatcher this wrapper is not even started for such a call.
if source "${BASH_SOURCE[0]%/*}/_hook_bash_cheap.sh" 2>/dev/null && hook_bash_cannot_fire 'tmux'; then exit 0; fi

source "$(cd "$(dirname "$0")" && pwd)/_paths.sh" 2>/dev/null || exit 0
source "$(cd "$(dirname "$0")" && pwd)/_platform.sh" 2>/dev/null || exit 0
export PROJECT_ROOT

SCRIPT_PATH="$PROJECT_ROOT/core/scripts/tmux-self-kill-gate.py"
[ -f "$SCRIPT_PATH" ] || exit 0

python3 "$SCRIPT_PATH" 2>/dev/null
exit 0
