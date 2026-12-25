#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-tool-call hook. Keep local: never add MCP or remote-service indirection here.
# PreToolUse[Skill] hook (core/config/hook-registry.json): a SUB-AGENT never starts a perpetual loop
# skill (), a WORKER BODY never starts the reducer's /aspirations or /boot, and no home starts
# /character-loop unless its profile.yaml selects the small loop (). The
# decision and its reasons live in subagent-loop-skill-gate.py. A payload that holds no "agent_id"
# and names none of those skills cannot be refused, so the wrapper leaves at once, before starting python
# (_hook_bash_cheap.sh's contract). No registry needles: only the Bash block declares them
# (test_hook_dispatch_needles.py), so the dispatcher starts this wrapper for every Skill call.
#
# SAFETY: fail open. Never exits non-zero; empty stdout + exit 0 = allow. The gate's stderr goes to
# a breakage log, as in parked-body-gate.sh: a non-empty core/logs/hook-fires/subagent-loop-skill-gate.err
# marks a gate that fails open because it is broken.
_HOOK_DIR="${0%/*}"
case "$_HOOK_DIR" in
    /*|[A-Za-z]:/*) : ;;
    "$0"|"")        _HOOK_DIR="$(cd "$(dirname "$0")" && pwd)" || exit 0 ;;
    *)              _HOOK_DIR="$(cd "$_HOOK_DIR" && pwd)" || exit 0 ;;
esac
if source "$_HOOK_DIR/_hook_bash_cheap.sh" 2>/dev/null \
    && hook_bash_cannot_fire '"agent_id"' '[Aa][Ss][Pp][Ii][Rr][Aa][Tt][Ii][Oo][Nn][Ss]' '[Bb][Oo][Oo][Tt]' '[Cc][Hh][Aa][Rr][Aa][Cc][Tt][Ee][Rr]-[Ll][Oo][Oo][Pp]'; then exit 0; fi
source "$_HOOK_DIR/_python_launcher.sh" 2>/dev/null || exit 0
rt_python_launcher_into PYLAUNCH || exit 0
_ERR_DIR="$_HOOK_DIR/../logs/hook-fires"
_HF_ERR="$_ERR_DIR/subagent-loop-skill-gate.err"
[[ -z ${PYTEST_CURRENT_TEST-} ]] || _HF_ERR=/dev/null  # a test run is not a fire: no breakage log ()
[[ $_HF_ERR == /dev/null ]] || mkdir -p "$_ERR_DIR" 2>/dev/null
$PYLAUNCH "$_HOOK_DIR/subagent-loop-skill-gate.py" 2>>"$_HF_ERR"
exit 0
