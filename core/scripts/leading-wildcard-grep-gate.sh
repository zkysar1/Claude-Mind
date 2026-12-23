#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# Entry sentinel for hook-fire-audit () — FIRST executable line,
# bash-builtin only, fail-open. mtime of core/logs/hook-fires/leading-wildcard-grep-gate
# = last fire of this hook.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/leading-wildcard-grep-gate" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true

# PreToolUse[Bash] hook (goal , guard-7453). Refuses a `grep -o` whose
# pattern opens with a bounded wildcard when it scans a world JSONL store. The
# predicate lives in _leading_wildcard_grep_predicate.py (single source of truth).
#
# Thin bash wrapper. The Python body lives in leading-wildcard-grep-gate.py because
# a heredoc on `python -` would consume stdin before json.load runs (same reason
# as silent-zero-gate.sh and bash-path-resolution-hook.sh).
#
# SAFETY: fail open on ANY error. Never exits non-zero. Never emits malformed
# JSON. Empty stdout + exit 0 = "approve with no mutation" per Claude Code's
# PreToolUse hook contract.

# : leave before _paths.sh when the raw payload lacks the token every deny path needs: a .jsonl operand (find_violation's own cheap exit also needs a brace, which the JSON envelope always carries, so it is not usable here).
# The pattern is anchored AFTER the "command" key because the envelope's own transcript_path ends in .jsonl: a bare .jsonl needle matched every real payload and the gate never left (measured 2026-11-07, 35 ms vs 4 ms). The command's value always follows its key, so this is still a superset.
# A superset, so a deny is never skipped; see _hook_bash_cheap.sh.
if source "${BASH_SOURCE[0]%/*}/_hook_bash_cheap.sh" 2>/dev/null && hook_bash_cannot_fire '"command".*\.jsonl'; then exit 0; fi

# Resolve this script's dir ONCE, without a subprocess (see silent-zero-gate.sh for
# the measured per-call cost of `dirname`/`pwd` on every Bash call).
_HOOK_DIR="${0%/*}"
case "$_HOOK_DIR" in
    /*|[A-Za-z]:/*) : ;;
    "$0"|"")        _HOOK_DIR="$(cd "$(dirname "$0")" && pwd)" || exit 0 ;;
    *)              _HOOK_DIR="$(cd "$_HOOK_DIR" && pwd)" || exit 0 ;;
esac
# _paths.sh exports WORLD_PATH/WORLD_DIR, which the predicate reads to recognise a
# store spelled as the real world path rather than `$WORLD_PATH/...` or `world/...`.
source "$_HOOK_DIR/_paths.sh" 2>/dev/null || exit 0
source "$_HOOK_DIR/_platform.sh" 2>/dev/null || exit 0
export PROJECT_ROOT

SCRIPT_PATH="$PROJECT_ROOT/core/scripts/leading-wildcard-grep-gate.py"
[ -f "$SCRIPT_PATH" ] || exit 0

# Capture the gate's OWN stderr to a breakage log instead of discarding it: a
# module-load failure escapes the in-main try/except and would otherwise vanish
# into /dev/null while `exit 0` fails open -- a dead gate that silently approves.
# A non-empty core/logs/hook-fires/leading-wildcard-grep-gate.err marks a broken gate.
_HF_ERR="$PROJECT_ROOT/core/logs/hook-fires/leading-wildcard-grep-gate.err"
[[ -z ${PYTEST_CURRENT_TEST-} ]] || _HF_ERR=/dev/null  # a test run is not a fire: no breakage log ()
python3 "$SCRIPT_PATH" 2>>"$_HF_ERR"
exit 0
