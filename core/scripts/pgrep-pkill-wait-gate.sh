#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# Entry sentinel for hook-fire-audit () — FIRST executable line,
# bash-builtin only, fail-open. mtime of core/logs/hook-fires/pgrep-pkill-wait-gate
# = last fire of this hook.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/pgrep-pkill-wait-gate" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true

# PreToolUse[Bash] hook (goal ). Refuses a loop that polls a
# pgrep -f / pkill -f whose pattern, read as a regex, matches the Bash call's own
# command text (the self-matching wait loop that wedged the zeta pane for 26h), and
# advises on a while/until sleep loop with no deadline. Both tests live in
# _pgrep_pkill_wait_predicate.py (single source of truth).
#
# Thin bash wrapper. The Python body lives in pgrep-pkill-wait-gate.py because a
# heredoc on `python -` would consume stdin before json.load runs (same reason
# as silent-zero-gate.sh and bash-path-resolution-hook.sh).
#
# SAFETY: fail open on ANY error. Never exits non-zero. Never emits malformed
# JSON. Empty stdout + exit 0 = "approve with no mutation" per Claude Code's
# PreToolUse hook contract.

# : leave before _paths.sh when the raw payload lacks pgrep, pkill, or a while/until loop that sleeps (the deny needs the tool, the advisory needs the loop and the sleep).
# A superset, so a finding is never skipped; see _hook_bash_cheap.sh.
if source "${BASH_SOURCE[0]%/*}/_hook_bash_cheap.sh" 2>/dev/null && hook_bash_cannot_fire 'pgrep|pkill|(while|until).*sleep'; then exit 0; fi

# Resolve this script's dir ONCE, without a subprocess (see silent-zero-gate.sh for
# the measured per-call cost of `dirname`/`pwd` on every Bash call).
_HOOK_DIR="${0%/*}"
case "$_HOOK_DIR" in
    /*|[A-Za-z]:/*) : ;;
    "$0"|"")        _HOOK_DIR="$(cd "$(dirname "$0")" && pwd)" || exit 0 ;;
    *)              _HOOK_DIR="$(cd "$_HOOK_DIR" && pwd)" || exit 0 ;;
esac
# _paths.sh supplies PROJECT_ROOT, which locates the .py body and the breakage log.
source "$_HOOK_DIR/_paths.sh" 2>/dev/null || exit 0
source "$_HOOK_DIR/_platform.sh" 2>/dev/null || exit 0
export PROJECT_ROOT

SCRIPT_PATH="$PROJECT_ROOT/core/scripts/pgrep-pkill-wait-gate.py"
[ -f "$SCRIPT_PATH" ] || exit 0

# D3 (): capture the gate's OWN stderr to a breakage log instead of
# discarding it: a module-load failure escapes the in-main try/except and would
# otherwise vanish into /dev/null while `exit 0` fails open -- a dead gate that
# silently approves. stdout (the hook decision channel) is untouched, so the
# PreToolUse contract and the fail-open exit are unchanged; a non-empty
# core/logs/hook-fires/pgrep-pkill-wait-gate.err now marks a broken gate.
_HF_ERR="$PROJECT_ROOT/core/logs/hook-fires/pgrep-pkill-wait-gate.err"
[[ -z ${PYTEST_CURRENT_TEST-} ]] || _HF_ERR=/dev/null  # a test run is not a fire: no breakage log ()
python3 "$SCRIPT_PATH" 2>>"$_HF_ERR"
exit 0
