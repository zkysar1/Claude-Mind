#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path.
# Hook fire-audit sentinel ()
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/tree-growth-gate" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true

# PreToolUse[Write|Edit|MultiEdit] gate — a knowledge-tree node at 80% of its
# Read cap grows by a topical child, not by another dated section appended to it.
# Thin bash wrapper. Python body lives in tree-growth-gate.py, which owns scope
# (tree_write_fence.in_scope) and the decision.
#
# Fast path: the payload is read once here, and python starts only when the
# payload names knowledge/tree at all; every other write costs a cat and a glob.
# The python side re-checks scope exactly.
#
# SAFETY: fail open on ANY error; always exit 0 (guard-591).
payload=$(cat 2>/dev/null; printf x) || exit 0
payload=${payload%x}
case $payload in *knowledge*tree*) ;; *) exit 0 ;; esac

source "$(cd "$(dirname "$0")" && pwd)/_paths.sh" 2>/dev/null || exit 0
source "$(cd "$(dirname "$0")" && pwd)/_platform.sh" 2>/dev/null || exit 0
export PROJECT_ROOT

SCRIPT_PATH="$PROJECT_ROOT/core/scripts/tree-growth-gate.py"
[ -f "$SCRIPT_PATH" ] || exit 0

printf '%s' "$payload" | python3 "$SCRIPT_PATH" 2>/dev/null
exit 0
