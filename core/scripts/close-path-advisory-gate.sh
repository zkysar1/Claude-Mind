#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-tool-call latency budget / hook critical path. Keep local: never add MCP or remote-service indirection here.
# Entry sentinel for hook-fire-audit () — FIRST executable line,
# bash-builtin only, fail-open. mtime of core/logs/hook-fires/close-path-advisory-gate
# = last fire of this hook.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/close-path-advisory-gate" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true

# PreToolUse[Bash|Read|Grep] hook — ADVISORY when a call reads the close machinery's source
# (the gates, iteration-close.sh, the verify pre-flight). The measured class, the predicate
# and the text: _close_path_predicate.py.
#
# Thin bash wrapper. The Python body lives in close-path-advisory-gate.py
# because a heredoc on `python -` would consume stdin before json.load runs.
#
# SAFETY: fail open on ANY error. Never exits non-zero. Never emits malformed
# JSON. Empty stdout + exit 0 = "approve with no mutation" per Claude Code's
# PreToolUse hook contract. NEVER propagate the python rc (guard-591).

# : leave before _paths.sh when the raw payload names none of the close files (a superset of
# CLOSE_FILES in _close_path_predicate.py, so a finding is never skipped; see _hook_bash_cheap.sh).
if source "${BASH_SOURCE[0]%/*}/_hook_bash_cheap.sh" 2>/dev/null && hook_bash_cannot_fire 'closure_evidence|closure-evidence|residual_work|verify-preflight|iteration-close|recurring-close|aspirations-verify'; then exit 0; fi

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

SCRIPT_PATH="$PROJECT_ROOT/core/scripts/close-path-advisory-gate.py"
[ -f "$SCRIPT_PATH" ] || exit 0

python3 "$SCRIPT_PATH" 2>/dev/null
exit 0
