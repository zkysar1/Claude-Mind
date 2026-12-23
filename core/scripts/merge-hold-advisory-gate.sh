#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook critical path. Keep local: never add MCP or remote-service indirection here.
# Entry sentinel for hook-fire-audit () — FIRST executable line,
# bash-builtin only, fail-open. mtime of core/logs/hook-fires/merge-hold-advisory-gate
# = last fire of this hook.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/merge-hold-advisory-gate" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true

# PreToolUse[Bash] hook — ADVISORY carrying the deploy-hold verdict on a merge-shaped
# command (`gh pr merge`, a push to a default branch) (). It denies one thing:
# a merge the world's turn checker refuses ().
#
# Thin bash wrapper. The Python body lives in merge-hold-advisory-gate.py
# because a heredoc on `python -` would consume stdin before json.load runs.
#
# SAFETY: fail open on ANY error. Never exits non-zero. Never emits malformed
# JSON. Empty stdout + exit 0 = "approve with no mutation" per Claude Code's
# PreToolUse hook contract. NEVER propagate the python rc (guard-591).
#
# COST: only a merge-shaped command pays it (the world's checker answered in 6.7-11.5 s
# when measured), so the settings.json grant for this hook is 30 s, not the family's 15 s.

# : leave before _paths.sh when the raw payload lacks the words merge and push (the gate's own prefilter).
# A superset, so a finding is never skipped; see _hook_bash_cheap.sh.
if source "${BASH_SOURCE[0]%/*}/_hook_bash_cheap.sh" 2>/dev/null && hook_bash_cannot_fire 'merge|push'; then exit 0; fi

# Resolve this script's dir ONCE, without a subprocess (see
# embedded-block-extraction-gate.sh for the measured per-call cost of
# `dirname`/`pwd` on every Bash call).
_HOOK_DIR="${0%/*}"
case "$_HOOK_DIR" in
    /*|[A-Za-z]:/*) : ;;
    "$0"|"")        _HOOK_DIR="$(cd "$(dirname "$0")" && pwd)" || exit 0 ;;
    *)              _HOOK_DIR="$(cd "$_HOOK_DIR" && pwd)" || exit 0 ;;
esac
source "$_HOOK_DIR/_paths.sh" 2>/dev/null || exit 0
source "$_HOOK_DIR/_platform.sh" 2>/dev/null || exit 0
export PROJECT_ROOT

SCRIPT_PATH="$PROJECT_ROOT/core/scripts/merge-hold-advisory-gate.py"
[ -f "$SCRIPT_PATH" ] || exit 0

python3 "$SCRIPT_PATH" 2>/dev/null
exit 0
