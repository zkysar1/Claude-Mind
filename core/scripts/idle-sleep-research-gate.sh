#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# Entry sentinel for hook-fire-audit () — FIRST executable line,
# bash-builtin only, fail-open. mtime of core/logs/hook-fires/idle-sleep-research-gate
# = last fire of this hook.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/idle-sleep-research-gate" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true

# PreToolUse[Bash|Skill] hook (). Refuses an idle sleep (a bare or DRY_SLEEP interruptible-sleep.sh, or
# a plain sleep) taken before any research has started under the Zak-Code harness, and records the research-topic
# skill call that earns one. The predicate lives in _idle_sleep_research_predicate.py (single source of truth).
#
# Thin bash wrapper. The Python body lives in idle-sleep-research-gate.py because
# a heredoc on `python -` would consume stdin before json.load runs (same reason
# as silent-zero-gate.sh and bash-path-resolution-hook.sh).
#
# SAFETY: fail open on ANY error. Never exits non-zero. Never emits malformed
# JSON. Empty stdout + exit 0 = "approve with no mutation" per Claude Code's
# PreToolUse hook contract.

# : leave before _paths.sh when the raw payload cannot fire the gate: a refusal names sleep in the
# command, and a research record names research-topic in the skill input. A superset, so a deny is never
# skipped; see _hook_bash_cheap.sh.
if source "${BASH_SOURCE[0]%/*}/_hook_bash_cheap.sh" 2>/dev/null && hook_bash_cannot_fire 'sleep' 'research-topic'; then exit 0; fi

# The resident is served by Zak-Code; the fleet's Claude Code Bodies are not in scope (see the predicate).
[ -n "${ZAKCODE_SESSION:-}" ] && [ -z "${CLAUDECODE:-}" ] || exit 0

# Resolve this script's dir ONCE, without a subprocess (see silent-zero-gate.sh for
# the measured per-call cost of `dirname`/`pwd` on every Bash call).
_HOOK_DIR="${0%/*}"
case "$_HOOK_DIR" in
    /*|[A-Za-z]:/*) : ;;
    "$0"|"")        _HOOK_DIR="$(cd "$(dirname "$0")" && pwd)" || exit 0 ;;
    *)              _HOOK_DIR="$(cd "$_HOOK_DIR" && pwd)" || exit 0 ;;
esac
source "$_HOOK_DIR/_paths.sh" 2>/dev/null || exit 0
source "$_HOOK_DIR/_platform.sh" 2>/dev/null || exit 0

SCRIPT_PATH="$PROJECT_ROOT/core/scripts/idle-sleep-research-gate.py"
[ -f "$SCRIPT_PATH" ] || exit 0

# Capture the gate's OWN stderr to a breakage log instead of discarding it: a
# module-load failure escapes the in-main try/except and would otherwise vanish
# into /dev/null while `exit 0` fails open -- a dead gate that silently approves.
# A non-empty core/logs/hook-fires/idle-sleep-research-gate.err marks a broken gate.
_HF_ERR="$PROJECT_ROOT/core/logs/hook-fires/idle-sleep-research-gate.err"
[[ -z ${PYTEST_CURRENT_TEST-} ]] || _HF_ERR=/dev/null  # a test run is not a fire: no breakage log ()
python3 "$SCRIPT_PATH" 2>>"$_HF_ERR"
exit 0
