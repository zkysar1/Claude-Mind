#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# Entry sentinel for hook-fire-audit () — FIRST executable line,
# bash-builtin only, fail-open. mtime of core/logs/hook-fires/piped-wrapper-gate
# = last fire of this hook.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/piped-wrapper-gate" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true

# PreToolUse[Bash] hook — Layer A of the piped-wrapper defense ().
# Refuse a close, gate or store-write wrapper piped into a trimming reader (head, tail, grep, sed, awk, cut), which cuts the wrapper off with SIGPIPE or replaces its exit status
# The rule file (.claude/rules/no-piped-state-wrappers.md) is Layer B; piped-wrapper-audit.py is the
# Layer C detective over the committed corpus.
#
# Thin bash wrapper. The Python body lives in piped-wrapper-gate.py because a heredoc
# on `python -` would consume stdin before json.load runs (same reason as
# bash-path-resolution-hook.sh and bare-bash-authoring-gate.sh).
#
# SAFETY: fail open on ANY error. Never exits non-zero. Never emits malformed
# JSON. Empty stdout + exit 0 = "approve with no mutation" per Claude Code's
# PreToolUse hook contract.

# Leave before _paths.sh when the raw payload cannot hold a script followed, later, by a pipe into a trimming reader (the predicate reads
# nothing else). A superset, so a finding is never skipped. The registry entry holds the same needle: change both.
if source "${BASH_SOURCE[0]%/*}/_hook_bash_cheap.sh" 2>/dev/null && hook_bash_cannot_fire '[.](sh|py).*[|].*(head|tail|grep|egrep|fgrep|rg|sed|awk|gawk|mawk|cut)'; then exit 0; fi
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh" 2>/dev/null || exit 0
source "$(cd "$(dirname "$0")" && pwd)/_platform.sh" 2>/dev/null || exit 0
export PROJECT_ROOT

SCRIPT_PATH="$PROJECT_ROOT/core/scripts/piped-wrapper-gate.py"
[ -f "$SCRIPT_PATH" ] || exit 0

python3 "$SCRIPT_PATH" 2>/dev/null
exit 0
