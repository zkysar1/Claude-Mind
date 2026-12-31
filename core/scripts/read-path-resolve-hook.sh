#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Read-call latency budget / hook. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# Entry sentinel for hook-fire-audit () — FIRST executable line,
# bash-builtin only, fail-open. mtime of core/logs/hook-fires/read-path-resolve-hook
# = last fire of this hook.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/read-path-resolve-hook" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true

# PreToolUse[Read|Grep|Glob|LS] hook — resolve the `world/` and `meta/` virtual prefixes ().
#
# Thin bash wrapper. The Python body lives in read-path-resolve-hook.py because
# a heredoc on `python -` would consume stdin before the body reads it.
#
# SAFETY: fail open on ANY error. Never exits non-zero. Never emits malformed
# JSON. Empty stdout + exit 0 = "approve with no mutation" per Claude Code's
# PreToolUse hook contract.
#
# Source _paths.sh + _platform.sh as path-resolution-hook.sh does: required on
# Windows so `python3` resolves to core/scripts/.python-shim/python3 AND so
# PROJECT_ROOT is in cygpath (C:/...) form.
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh" 2>/dev/null || exit 0
source "$(cd "$(dirname "$0")" && pwd)/_platform.sh" 2>/dev/null || exit 0
export PROJECT_ROOT

SCRIPT_PATH="$PROJECT_ROOT/core/scripts/read-path-resolve-hook.py"
[ -f "$SCRIPT_PATH" ] || exit 0

python3 "$SCRIPT_PATH" 2>/dev/null
exit 0
