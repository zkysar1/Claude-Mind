#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# Entry sentinel for hook-fire-audit () — FIRST executable line,
# bash-builtin only, fail-open. mtime of core/logs/hook-fires/context-reads-gate
# = last fire of this hook.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/context-reads-gate" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true

# PreToolUse[Read] hook — gate duplicate file reads.
# Reads JSON from stdin (tool_input.file_path), checks context-reads tracker.
# Exit 0 = allow read, Exit 2 = block (already in context).
# Partial reads (offset/limit/pages) always pass — only full reads are gated.
set -euo pipefail

# NECESSARY-CONDITION scope filter (pure bash). It may admit too much and MUST NEVER turn away a path context-reads.py gates:
# cmd_gate returns 0 for any path outside is_in_scope (core/config, .claude/skills, <world>/knowledge/tree, <world>/conventions and
# the two aspirations-compact files). Keep it a superset of that list; test_hook_payload_fast_path.py checks it against the live
# TRACKED_PREFIXES/TRACKED_FILES. The tracker clean-up cmd_gate does first for a stale session is done by the SAME read's record
# hook, which has no filter (its scope is the widest), so no decision here waits on it.
# NOT BY ITS WORDS ALONE (). context-reads.py judges the RESOLVED path, and resolving folds what the text does not show:
# dot segments and doubled separators, a relative path set on its own folder and, where the file system is blind to case, any
# spelling of a name; a Windows host also opens the same file for a name ending in a dot or a space, a short name (CONVEN~1) and
# a stream suffix after a name (measured 2026-12-17, each one). A path written one of those ways can hold none of the words below
# and still be in scope. So only an absolute path with none of that in it is judged by its words, in lower case; every other path
# goes on to python. LC_ALL=C keeps the lower-casing to the 26 letters in any locale. A link whose own name hides the words is
# beyond a check of the text, on every host.
_in_scope_hint() {
    local LC_ALL=C
    local _fp_norm="${1//\\//}"
    case "$_fp_norm" in
        ??*:*) return 0 ;;
        /*|?:/*) ;;
        *) return 0 ;;
    esac
    case "${_fp_norm,,}" in
        *core/config*|*.claude/skills*|*knowledge/tree*|*conventions*|*aspirations-compact*|*//*|*./*|*\ /*|*~*) return 0 ;;
    esac
    return 1
}

# Payload front-end ( u10): _hook_payload.sh reads the common payload in bash, so the interpreter that json.load-s stdin
# below starts only for a payload it does not recognise (stdin is then put back and that line runs exactly as it always did).
# Sourced BEFORE _paths.sh, so a ranged read, an empty path or a path nothing gates leaves here having paid for neither. The
# exits repeat the ones below, taken early; an unrecognised payload skips them and behaves exactly as before.
_hp_ok=0
if source "${BASH_SOURCE[0]%/*}/_hook_payload.sh" 2>/dev/null && hook_payload_try partial_sid_fp; then
    _hp_ok=1
    if [ -z "$HP_FP" ] || [ "$HP_PARTIAL" = "1" ]; then
        exit 0
    fi
    _in_scope_hint "$HP_FP" || exit 0
fi
# _paths.sh is loaded before this hook knows whose session it is: MIND_AGENT is not injected in Read hooks, and the binding is read
# further down, from the session id. With two or more agents on the box _paths.sh then takes the first agent's conf and says so on
# stderr. This hook's stderr is not unread: on a block (exit 2) it is the text the reader is shown, so every refused read opened
# with a warning about a hook miss that had not happened (, ). What _paths.sh says is dropped here. A session
# no agent is bound to is still told: context-reads.py is then started with no agent, and its own loader prints the same notice.
# NOT CHANGED: context-reads.py is still handed the world and meta paths _paths.sh took from that first conf (MIND_WORLD,
# MIND_META), which matters only where the agents' confs differ (). Reading the binding first would end that too; it
# is not free where the payload front-end above does not answer (until 2026-12-17 that was every payload of a Windows host,
# ): one more process on each ranged read, 194 ms of an 807 ms call (measured 2026-12-14).
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh" 2>/dev/null

# Extract file_path, session_id, and detect partial read parameters
if [ "$_hp_ok" = 1 ]; then
    read_info=$HP_INFO
else
    read_info=$(python3 -c "
import sys,json
d = json.load(sys.stdin)
ti = d.get('tool_input',{})
fp = ti.get('file_path','')
partial = '1' if (ti.get('offset') is not None or ti.get('limit') is not None or ti.get('pages') is not None) else '0'
sid = d.get('session_id','')
print(f'{partial}|{sid}|{fp}')
" 2>/dev/null)
fi

partial="${read_info%%|*}"
rest="${read_info#*|}"
session_id="${rest%%|*}"
file_path="${rest#*|}"

if [ -z "$file_path" ] || [ "$partial" = "1" ]; then
    exit 0  # No file_path or partial read — always allow
fi

sid_arg=""
if [ -n "$session_id" ]; then
    sid_arg="--session-id $session_id"
fi

# Resolve agent from session_id — MIND_AGENT is not injected in Read hooks.
# ORDER-CRITICAL: must stay BEFORE `source _platform.sh`; MSYS_NO_PATHCONV
# (set by _platform.sh) breaks session-binding-read.sh on Git Bash ().
AGENT_NAME="${MIND_AGENT:-}"
if [ -z "$AGENT_NAME" ] && [ -n "$session_id" ]; then
    AGENT_NAME="$(bash "$CORE_ROOT/scripts/session-binding-read.sh" "$session_id" 2>/dev/null || true)"
fi

source "$CORE_ROOT/scripts/_platform.sh"
# `exec env VAR=... cmd` — NOT `exec VAR=... cmd`. Prefix assignments are only
# parsed at the start of a simple command; after the word `exec` they become
# exec's FIRST ARGUMENT, so bash tries to run a program literally named
# "MIND_AGENT=..." and dies rc=127 ("not found"). Because hooks fail open on
# non-{0,2} exits, the old form silently disabled read-gating on EVERY Read
# (found 2026-07-07 during the bravo dual-runner investigation).
exec env MIND_AGENT="${AGENT_NAME:-}" python3 "$CORE_ROOT/scripts/context-reads.py" gate $sid_arg "$file_path"
