#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# Entry sentinel for hook-fire-audit () — FIRST executable line,
# bash-builtin only, fail-open. mtime of core/logs/hook-fires/git-pull-rebase-gate
# = last fire of this hook.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/git-pull-rebase-gate" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true

# PreToolUse[Bash] hook — Layer A of the git-pull-rebase defense ().
# Refuses a worker Body's git REBASE in any spelling (git rebase, pull --rebase and its
# abbreviations, a rebasing setting by -c/--config-env/GIT_CONFIG_*/git config, a
# rebasing alias, and the same behind a wrapper, group or nested shell), naming the safe
# alternative: bash core/scripts/worker-own-merge.sh start. A rebase rewrites the
# carrier tip out of reach and wedges every carrier push (two worker Bodies, 2026-12-17).
# The rule file (.claude/rules/git-pull-rebase.md) is Layer B; there is no Layer C.
#
# Thin bash wrapper. The Python body lives in git-pull-rebase-gate.py because a heredoc
# on `python -` would consume stdin before json.load runs.
#
# SAFETY: fail open on ANY error. Never exits non-zero. Never emits malformed JSON.
# Empty stdout + exit 0 = "approve with no mutation" per Claude Code's PreToolUse hook
# contract.

# : leave before _paths.sh when the raw payload lacks the lowercase text git
# (the gate's own first line returns on its absence). A superset, so a finding is never
# skipped; see _hook_bash_cheap.sh.
if source "${BASH_SOURCE[0]%/*}/_hook_bash_cheap.sh" 2>/dev/null && hook_bash_cannot_fire 'git'; then exit 0; fi

_HOOK_DIR="${0%/*}"
case "$_HOOK_DIR" in
    /*|[A-Za-z]:/*) : ;;
    "$0"|"")        _HOOK_DIR="$(cd "$(dirname "$0")" && pwd)" || exit 0 ;;
    *)              _HOOK_DIR="$(cd "$(dirname "$0")" && pwd)" || exit 0 ;;
esac
source "$_HOOK_DIR/_paths.sh" 2>/dev/null || exit 0
source "$_HOOK_DIR/_platform.sh" 2>/dev/null || exit 0
export PROJECT_ROOT

SCRIPT_PATH="$PROJECT_ROOT/core/scripts/git-pull-rebase-gate.py"
[ -f "$SCRIPT_PATH" ] || exit 0

python3 "$SCRIPT_PATH" 2>/dev/null
exit 0
