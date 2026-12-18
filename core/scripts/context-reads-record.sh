#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-tool-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here. The one exception is the single loopback hop to the already-running daemon that core/scripts/_hook_eval.sh tries before the body below (, owner decision c142, hook-tax plan section 8): it never spawns the daemon, and any failure runs this file's original body unchanged.
# PostToolUse[Read] hook — record file reads into context-reads tracker.
# Reads JSON from stdin (tool_input.file_path), records if in scope.
# Ranged reads (offset/limit/pages) ARE recorded, flagged --partial ().
# They used to be dropped here, which made the read-before-edit advisory assert
# "has not been Read this session" about a file just read — on every large file,
# since a large file is exactly the one read with offset/limit. --partial keeps
# them visible to that advisory while invisible to the BLOCKING dedup gate; see
# PARTIAL_PREFIX in context-reads.py for why that split is load-bearing.
set -euo pipefail

# Daemon fast path ( u22): one loopback call BEFORE anything else. The daemon records the read with the same engine
# (core/scripts/context_reads.py) the script below ends in, and answers 200 only when it did. On any other outcome (daemon down,
# timeout, a call it declines, a token configured, flag off) the body below runs exactly as it always did, on the same stdin.
# HOOKS_DAEMON_ENABLED=0 turns the hop off. Contract and the one-hop limit: core/scripts/_hook_eval.sh.
if [ "${HOOKS_DAEMON_ENABLED:-1}" != 0 ]; then
    source "${BASH_SOURCE[0]%/*}/_hook_eval.sh" 2>/dev/null && hook_eval_try context-reads-record PostToolUse && exit 0
fi

# Payload front-end ( u10): _hook_payload.sh reads the common payload in bash, so the interpreter that json.load-s stdin
# below starts only for a payload it does not recognise (stdin is then put back and that line runs exactly as it always did).
# Sourced BEFORE _paths.sh; it sources nothing, so the ORDER-CRITICAL rule on _platform.sh further down is untouched.
_hp_ok=0
if source "${BASH_SOURCE[0]%/*}/_hook_payload.sh" 2>/dev/null && hook_payload_try partial_sid_fp; then
    _hp_ok=1
fi
# _paths.sh is loaded before this hook knows whose session it is, as in context-reads-gate.sh: MIND_AGENT is not injected in Read
# hooks, and the binding is read a few lines down. With two or more agents on the box _paths.sh then takes the first agent's conf
# and warns of a hook miss on stderr. No miss has happened, and the warning went out on every Read: the dispatcher passes on what an
# exit-0 child says on stderr (: 171 bytes a call, measured 2026-12-16). What _paths.sh says is dropped here. A session
# no agent is bound to is still told: context-reads.py is then started with no agent, and its own loader warns of the same thing.
# The dispatcher can speak for this hook only while a start of it says nothing on stderr (core/scripts/hook_inprocess.py).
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

if [ -z "$file_path" ]; then
    exit 0  # Nothing to record
fi

sid_arg=""
if [ -n "$session_id" ]; then
    sid_arg="--session-id $session_id"
fi

partial_arg=""
if [ "$partial" = "1" ]; then
    partial_arg="--partial"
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
# "MIND_AGENT=..." and dies rc=127 ("not found"). PostToolUse hook errors are
# swallowed, so the old form silently disabled read-RECORDING on every Read —
# the tracker never accumulated entries (found 2026-07-07, twin of the same
# bug in context-reads-gate.sh).
exec env MIND_AGENT="${AGENT_NAME:-}" python3 "$CORE_ROOT/scripts/context-reads.py" record $sid_arg $partial_arg "$file_path"
