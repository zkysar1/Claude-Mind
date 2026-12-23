#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook critical path. Keep local: never add MCP or remote-service indirection here.
# Entry sentinel for hook-fire-audit () — FIRST executable line,
# bash-builtin only, fail-open. mtime of core/logs/hook-fires/mind-free-pr-gate
# = last fire of this hook.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/mind-free-pr-gate" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true

# PreToolUse[Bash] hook — HARD DENY on a raw `gh pr create` / `gh pr merge` /
# `git push` whose command text carries a Mind term AND whose --repo names a
# repo in MIND_FREE_REPOS (, guard-7462). product-pr-flow.sh carries
# the same scan on its own route; this gate closes the RAW route around it.
#
# Thin bash wrapper. The Python body lives in mind-free-pr-gate.py
# (mirrors git-hook-bypass-gate.sh — a heredoc on `python -` would consume
# stdin before json.load runs).
#
# SAFETY: fail open on ANY error. Empty stdout + exit 0 = "approve with no
# mutation" per Claude Code's PreToolUse hook contract. Exit 2 = deny (the
# Python body emits the JSON block response). NEVER propagate unexpected rcs
# other than the documented deny (guard-591).

# Cheap prefilter: leave before _paths.sh when the raw payload lacks any of
# the gate's trigger words (a superset of what the gate needs to see).
if source "${BASH_SOURCE[0]%/*}/_hook_bash_cheap.sh" 2>/dev/null && hook_bash_cannot_fire 'gh pr' 'git push'; then exit 0; fi

# Resolve this script's dir ONCE without a subprocess (see
# embedded-block-extraction-gate.sh for the measured per-call cost).
_HOOK_DIR="${0%/*}"
case "$_HOOK_DIR" in
    /*|[A-Za-z]:/*) : ;;
    "$0"|"")        _HOOK_DIR="$(cd "$(dirname "$0")" && pwd)" || exit 0 ;;
    *)              _HOOK_DIR="$(cd "$_HOOK_DIR" && pwd)" || exit 0 ;;
esac
source "$_HOOK_DIR/_paths.sh" 2>/dev/null || exit 0
source "$_HOOK_DIR/_platform.sh" 2>/dev/null || exit 0
export PROJECT_ROOT

SCRIPT_PATH="$PROJECT_ROOT/core/scripts/mind-free-pr-gate.py"
[ -f "$SCRIPT_PATH" ] || exit 0

PYBIN="${PYTHON_BIN:-python3}"
command -v "$PYBIN" >/dev/null 2>&1 || PYBIN=python
"$PYBIN" "$SCRIPT_PATH" 2>/dev/null
rc=$?
# The Python body exits 2 ONLY for a documented deny (it prints the JSON block
# response itself). Every other non-zero is an internal error: approve.
if [ "$rc" -ne 2 ] && [ "$rc" -ne 0 ]; then exit 0; fi
exit "$rc"