#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here. The one exception is the single loopback hop to the already-running daemon that core/scripts/_hook_eval.sh tries before the body below (, owner decision c142, hook-tax plan section 8): it never spawns the daemon, and any failure runs this file's original body unchanged.
# bash-edit-record.sh — PostToolUse[Bash] companion to uncommitted-edits-record.sh.
#
# Closes the rb-1761 Bash-blind gap. uncommitted-edits-record.sh fires only on
# PostToolUse[Write|Edit|MultiEdit], so neutral-path framework files an agent
# CREATES or MODIFIES via the Bash tool (heredoc `cat >`, `cp`, `sed -i`, a
# build script that writes a file, a formatter, codegen) never land in
# <agent>/session/uncommitted-edits.jsonl. The partner-uncommitted-log filter
# in iteration-commit.sh () reads that log to drop partner-authored
# neutral files from a committer's `git add`. Bash-created files are invisible
# to it, so a partner's iteration-commit sweeps them — the 
# over-inclusion class (events.py, knowledge-graph-build.py: 545 LOC committed
# under the wrong agent with no fresh-eyes review, 2026-06-20).
#
# This hook records the Bash-tool delta into the SAME log so the EXISTING
# filter sees it too. PURELY ADDITIVE: no change to iteration-commit.sh, no
# denylist->allowlist flip. rb-1794 warns an allowlist on an INCOMPLETE log
# silently drops self-authored work; completing the log is the safe prerequisite
# and this is that step.
#
# SIGNAL — a cursor (last scan epoch) in the agent-wide session/ dir, shared
# by every session of the agent. On each Bash PostToolUse,
# record neutral framework files whose mtime is NOT OLDER than the cursor (i.e.
# files changed since any session of this agent last ran this hook) then
# advance the cursor. mtime-delta (NOT a cumulative `git status`) bounds
# recording to recent changes; cumulative recording would absorb pre-existing
# partner WIP into this agent's OWN log and re-include it at commit time
# (), causing the very over-inclusion this prevents. First run of a
# session sets the cursor and records nothing (no prior window to bound the delta).
#
# SESSION STAMP (, ) — each record carries `sid`, the
# session that made the change; iteration-commit.sh --session-sid keys on it.
# The cursor is shared, so a change is recorded ONCE, by the first session whose
# command ends after it, and that session is often NOT the writer: a session
# running a long command was stamped with every sibling edit made meanwhile. So
# the stamp comes from the in-flight WINDOWS in _bash_inflight.py instead.
# bash-agent-inject opens one per command, this hook closes its own, and a change
# goes to the ONE session of this agent whose command was running when the file
# changed. Several such sessions: sid "" plus `candidates` (ambiguous). None:
# sid "" (a background job, a Write edit, another agent). --session-sid stages
# neither. Rows dedup on (file, mtime): on file alone, one stale row for a file
# hid every later change to it.
#
# OTHER AGENTS () — agents can share a checkout, and the scan of each
# finds every change in it. So a change that another agent's Write/Edit recorder
# logged gets no row here, and a change made while a command of another agent ran
# too is ambiguous: sid "", all their sessions in `candidates`, those agents in
# `other_agents`.
#
# NO GIT — the scan is a filesystem mtime walk, never `git status`/`git
# ls-files`. Adding a git command to every Bash call across all agents would
# increase shared-index .lock contention (more commit failures, the opposite of
# the goal). A walk of core/ + .claude/ is index-lock-free.
#
# GIT-IGNORED TREES ARE NOT WALKED () — the hooks rewrite files under
# core/logs/ on every Bash call and, since rows dedup on (file, mtime), each touch
# became a row: 36k a day per agent, none committable, all re-read by every call
# (0.7 s on a 27 MB log) and re-uploaded with the log. _edit_record_skip.py names
# the trees (the .gitignore directory rules under the two scan roots), so the walk
# needs no git to leave them out.
#
# COST ( u12) — this hook runs after every Bash call and the event lasts as long as its slowest hook, which this was (77 ms in
# the census of plan section 17). The work is ONE interpreter (`python3 -S` on bash-edit-record.py) started after bash has settled the agent, the cursor
# and the session id; a call with nothing to do (no cursor yet, a session bound to no agent) starts none. The edit log is opened only
# when a file changed. Pinned by tests/test_bash_edit_record_fast_path.py; measurements: hook-tax plan, section 18.
#
# DAEMON HOP ( u29) — the first thing the hook does is one loopback call to the daemon (core/scripts/_hook_eval.sh). The
# daemon settles the same agent, cursor and session id from the envelope and calls the function bash-edit-record.py calls
# (core/scripts/_bash_edit_record.py), so a served call starts no interpreter here at all. Pinned by
# mind_api/tests/test_hook_eval_bash_edit_record.py, which drives this file and the endpoint through the same sequences.
#
# Fail-open EVERYWHERE (guard-141): a record failure must NEVER block the LLM's
# command. No `set -e`. No `set -o pipefail`. Every probe guarded.

set -u

# Daemon fast path ( u29): one loopback call BEFORE anything else. The daemon records with the same function
# bash-edit-record.py calls, and answers 200 only when it did. On any other outcome (daemon down, timeout, a call it declines, a token
# configured, flag off) the body below runs exactly as it always did, on the same stdin. HOOKS_DAEMON_ENABLED=0 turns the hop off.
# Contract and the one-hop limit: core/scripts/_hook_eval.sh.
if [ "${HOOKS_DAEMON_ENABLED:-1}" != 0 ]; then
    source "${BASH_SOURCE[0]%/*}/_hook_eval.sh" 2>/dev/null && hook_eval_try bash-edit-record PostToolUse && exit 0
fi

SCRIPT_DIR="$(cd "$(dirname "$0")" 2>/dev/null && pwd)" || exit 0
# _paths.sh MUST precede any python3 call (puts core/scripts/.python-shim on
# PATH so `python3` dispatches to `py -3`, not the Windows Store stub) AND it
# exports PROJECT_ROOT, AGENTS_PARENT_DIR, and the agent_dir() helper.
# shellcheck disable=SC1091
source "$SCRIPT_DIR/_paths.sh" 2>/dev/null || exit 0

# PostToolUse[Bash] hooks receive NO MIND_AGENT in env — PreToolUse[Bash]'s
# bash-agent-inject stamps the COMMAND env, not the hook env. Resolve the agent
# from the payload's session_id exactly like tree-sync-check.sh does.
#
# The payload is read for at most BASH_EDIT_RECORD_STDIN_TIMEOUT_S (default 10 s, inside the 15 s this hook is registered with): a stdin that
# never reaches EOF (an inherited pipe whose writer is gone) held this hook, and the Bash call behind it, for the life of the process
# (rb-1568, ). `timeout` cannot interrupt a Windows pipe read (rb-1890), so an MSYS or Cygwin host, and a host with no `timeout`,
# read as this hook always did.
input=""
case "${OSTYPE:-}" in
    msys*|cygwin*) input=$(cat 2>/dev/null) || exit 0 ;;
    *)
        if command -v timeout >/dev/null 2>&1; then
            _ber_tmo=${BASH_EDIT_RECORD_STDIN_TIMEOUT_S:-10}
            [[ $_ber_tmo =~ ^[1-9][0-9]*$ ]] || _ber_tmo=10   # timeout reads 0 as "no bound at all"
            input=$(timeout "$_ber_tmo" cat 2>/dev/null); _ber_rc=$?
            case $_ber_rc in
                0) ;;
                125|126|127) input=$(cat 2>/dev/null) || exit 0 ;;   # timeout could not run cat: nothing was read, so read as before
                *) exit 0 ;;                                         # 124: the bound fired
            esac
        else
            input=$(cat 2>/dev/null) || exit 0
        fi ;;
esac

# The session id, from the payload's first key when it is plainly there ( u12): the harness writes compact JSON with "session_id"
# first, and a uuid holds no character a JSON string would escape. The window key hashes the command text, which here is the text
# bash-agent-inject emitted, and the python body derives it from the same payload (KEYSRC=stdin). A payload this does not read plainly (a
# spaced or reordered document, an id with any other character, a document that does not close) takes the interpreter every payload took
# before u12, unchanged: it prints session_id|window-key, and a failure to derive the key leaves it empty and the recorder running.
session_id=""
cmd_key=""
keysrc=""
_ber_head='{"session_id":"'
_ber_idchars='abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-'   # no range: a locale can widen A-Z
if [[ $input == "$_ber_head"* && $input == *"}" ]]; then
    _ber_rest=${input#"$_ber_head"}
    _ber_sid=${_ber_rest%%\"*}
    if [[ -n $_ber_sid && $_ber_sid != *[!$_ber_idchars]* && ${_ber_rest:${#_ber_sid}:1} == '"' ]]; then
        session_id=$_ber_sid
        keysrc=stdin
    fi
fi
if [ -z "$keysrc" ]; then
    _ids=$(printf '%s' "$input" | SDIR="$SCRIPT_DIR" python3 -c "
import sys, os, json
d = json.load(sys.stdin)
try:
    sys.path.insert(0, os.environ.get('SDIR', ''))
    from _bash_inflight import command_key
    key = command_key((d.get('tool_input') or {}).get('command') or '')
except Exception:
    key = ''
print(d.get('session_id', '') or '', key, sep='|')" 2>/dev/null || echo "")
    _ids="${_ids%$'\r'}"
    session_id="${_ids%%|*}"
    cmd_key="${_ids#*|}"
fi

agent="${MIND_AGENT:-}"
if [ -z "$agent" ] && [ -n "$session_id" ]; then
    # Phase 2.6 binding (preferred): agents/<name>/sessions/<SID>/binding.yaml
    for _bf in "$PROJECT_ROOT/${AGENTS_PARENT_DIR}"/*/sessions/"$session_id"/binding.yaml; do
        [ -f "$_bf" ] || continue
        _bd="${_bf%/sessions/*}"
        agent="${_bd##*/}"
        break
    done
    # Legacy fallback: pre-Phase-2.6 .active-agent-<SID>
    if [ -z "$agent" ]; then
        _binding="$PROJECT_ROOT/.active-agent-$session_id"
        if [ -f "$_binding" ]; then
            read -r agent < "$_binding" 2>/dev/null || true
            agent="${agent//[[:space:]]/}"
        fi
    fi
fi
[ -n "$agent" ] || exit 0

# Agent session dir via the _paths.sh SSOT helper — never hand-join
# PROJECT_ROOT/agent (path-resolution.md "Agent Paths").
_asd="$(agent_dir "$agent" 2>/dev/null)/session"
[ -d "$_asd" ] || exit 0
log_path="$_asd/uncommitted-edits.jsonl"
cursor_path="$_asd/.bash-edit-cursor"

# The clock and the cursor are read without a fork where bash can (4.2+ for the clock): `date` and `cat` were two processes on every Bash call.
printf -v now_epoch '%(%s)T' -1 2>/dev/null || now_epoch=$(date +%s 2>/dev/null || echo "")
case "$now_epoch" in ''|*[!0-9]*) exit 0 ;; esac

# First run of a session: set the cursor, record nothing. Without a prior
# window the delta is unbounded and would over-capture pre-existing partner WIP
# as this agent's (the cumulative-mis-attribution failure mode noted above).
if [ ! -f "$cursor_path" ]; then
    printf '%s\n' "$now_epoch" > "$cursor_path" 2>/dev/null || true
    exit 0
fi
{ cursor_epoch=$(<"$cursor_path"); } 2>/dev/null || cursor_epoch=""
case "$cursor_epoch" in
    ''|*[!0-9]*) cursor_epoch=$((now_epoch - 120)) ;;  # corrupt -> small window
esac

# Advance the cursor BEFORE scanning so the next Bash call bounds its own
# window from here; same-window re-records are deduped against the log below.
printf '%s\n' "$now_epoch" > "$cursor_path" 2>/dev/null || true

# Record neutral framework files with mtime in [cursor, now]. Python for
# portable mtime + JSONL. Scoped to core/ + .claude/ (where over-inclusion-prone
# framework files live: core/scripts/*.py|*.sh, core/config/*, .claude/skills,
# .claude/rules). goal_id is left empty: the partner filter keys only on `file`;
# a team-state round-trip per Bash call is not worth the hot-path latency.
#
# The work is bash-edit-record.py, started ONCE with the payload on stdin ( u12). Before u12 it was a heredoc here, and a second
# interpreter above it read the session id and hashed the command first. `-S` skips the `site` import (about half of an interpreter's start
# on this box, 11 ms against 22 on a loaded one): the body imports the standard library and two files beside it, nothing from site-packages.
LOGP="$log_path" CUR="$cursor_epoch" NOWE="$now_epoch" PROOT="$PROJECT_ROOT" SID="$session_id" \
    KEY="$cmd_key" KEYSRC="$keysrc" SDIR="$SCRIPT_DIR" SROOT="$(agent_sessions_root "$agent" 2>/dev/null)" \
    python3 -S "$SCRIPT_DIR/bash-edit-record.py" <<<"$input" 2>/dev/null || true

exit 0
