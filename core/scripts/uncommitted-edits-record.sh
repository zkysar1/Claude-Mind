#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# uncommitted-edits-record.sh — Append agent's uncommitted neutral-path edits.
#
# Closes the  between-claim attribution gap: 's concurrent-
# partner filter in iteration-commit.sh only sees partner.in_flight. When a
# partner's in_flight is null (inter-claim gap, pause-then-edit window), the
# filter has no signal and partner-authored neutral-path edits get absorbed
# by the wrong agent's commit. This log records {file, mtime, edit_ts,
# goal_id} per agent so iteration-commit can distinguish self-authored from
# partner-authored neutral-path files even when in_flight is cleared. Each
# record also carries `sid`, the session that made the edit ().
#
# Invocation: hook payload JSON on stdin. tool_input.file_path is read and
# normalized. Standard Claude Code PostToolUse[Write|Edit|MultiEdit] payload.
# Chained from tree-sync-check.sh because the .claude/settings.json deny rule
# (Edit(*/.claude/settings*)) prevents the agent from registering a new
# top-level hook; tree-sync-check already fires on the same matcher set.
#
# Storage: <agent>/session/uncommitted-edits.jsonl, append-only. Single
# writer per agent. Read by partner iteration-commit. Cleared by
# iteration-commit.sh after a successful self-commit.
#
# Neutral-path gate: skip paths under any known agent dir (handled by
# iteration-commit's namespace filter), WORLD_DIR (changelog-tracked),
# META_DIR (rare). Only paths at neutral locations (core/, .claude/,
# top-level files, bench/, etc.) get logged.
#
# Fail-open EVERYWHERE: a record failure must never block the LLM's edit.
# No `set -e`. No pipefail. All probes guarded with `|| true` or `2>/dev/null`.

set -u
SCRIPT_DIR="$(cd "$(dirname "$0")" 2>/dev/null && pwd)" || exit 0
# shellcheck disable=SC1091
source "$SCRIPT_DIR/_paths.sh" 2>/dev/null || exit 0
# py -3 on Windows, python3 elsewhere: never a bare `py -3` (, guard-1098).
source "$SCRIPT_DIR/_python_launcher.sh"
PYLAUNCH="$(rt_python_launcher)" || PYLAUNCH=python3
# shellcheck disable=SC1091
source "$SCRIPT_DIR/_hook_stdin.sh" 2>/dev/null || exit 0

# MIND_AGENT must be bound. Without it we have no destination log path.
if [ -z "${MIND_AGENT:-}" ]; then
    exit 0
fi

# Read hook payload JSON. Extract tool_input.file_path, and the session_id that
# made the edit: iteration-commit.sh --session-sid commits only records carrying
# its own id, so two sessions of one agent on one checkout never commit each
# other's work in progress (). One parse for both fields.
# Bounded (, rb-1568). The caller pipes the payload in, so EOF is certain there; the bound covers a direct run. A trip leaves
# input empty, no file_path parses, and the hook exits 0 below.
hook_stdin_read input 8
parsed=$(echo "$input" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('tool_input',{}).get('file_path','')); print(d.get('session_id',''))" 2>/dev/null || echo "")
parsed="${parsed//$'\r'/}"  # a Windows python ends lines \r\n; a kept \r would blank the id below
file_path="${parsed%%$'\n'*}"
session_id=""
case "$parsed" in *$'\n'*) session_id="${parsed#*$'\n'}" ;; esac
# A session id is a uuid; anything else is dropped rather than written into JSON.
case "$session_id" in *[!A-Za-z0-9_-]*) session_id="" ;; esac
if [ -z "$file_path" ]; then
    exit 0
fi

# The goal THIS editing session executes, printed as the row's goal_id text; nothing when it executes none
# (). The agent-keyed in_flight is the running loop's claim: read alone it stamped a chat session's
# and a worker's edits with the loop's goal. Keyed on the payload's session id, which is the id
# bash-agent-inject exports as MIND_SID for every claim, by the rule tree.py, retrieve.py and the daemon twin
# (hooks_eval._executing_goal_id) import from _executing_goal.py. Paths go in by env (CORE_ROOT is shell-only);
# a native Windows python reads the /c/... form as C:/..., since MSYS_NO_PATHCONV=1 is inherited.
executing_goal_id() {
    [ -n "$session_id" ] && [ -n "${WORLD_DIR:-}" ] || return 0
    SID_E="$session_id" AGENT_E="$MIND_AGENT" STATE_E="$AGENT_DIR/session" WORLD_E="$WORLD_DIR" \
        CORE_E="$CORE_ROOT/scripts" $PYLAUNCH - 2>/dev/null <<'PYEOF'
import json, os, re, sys
from pathlib import Path
def native(p):
    m = re.match(r"^/([A-Za-z])(/.*)?$", p) if os.name == "nt" else None
    return m.group(1).upper() + ":" + (m.group(2) or "/") if m else p
sys.path.insert(0, native(os.environ["CORE_E"]))
from _executing_goal import read_reducer_sid, resolve_executing_goal_id
world = Path(native(os.environ["WORLD_E"]))
gid = resolve_executing_goal_id(world, os.environ["AGENT_E"], os.environ["SID_E"],
                                read_reducer_sid(native(os.environ["STATE_E"])),
                                core_path=world / "team-state.yaml")
if gid:
    sys.stdout.buffer.write(json.dumps(gid, ensure_ascii=False).replace('"', "").encode("utf-8"))
PYEOF
}

# The payload's own spelling of the path, kept for the native interpreter that reads the mtime below
# (). tree-sync-check.sh sources _platform.sh, which exports MSYS_NO_PATHCONV=1, and this
# chained call inherits it. Git Bash then stops rewriting a /c/... value in a native program's
# environment, so a Windows python handed the /c/... form made below cannot stat it, reads mtime 0, and
# exits before the append: no Write, Edit or MultiEdit on a Windows box was recorded at all.
native_path="$file_path"

# Normalize backslashes (Windows Edit-tool payloads).
file_path="${file_path//\\//}"

# Normalize Windows drive-letter paths (C:/foo) to MSYS POSIX form (/c/foo)
# so the PROJECT_ROOT case match below works. Claude Code hooks deliver
# Windows-form paths; bash's `pwd` inside Git Bash returns POSIX-form. Before
# this normalization the case match silently failed on Windows: rel_path
# stayed absolute, the case-`/*` exit at line 62 did NOT match (C: doesn't
# start with /), top_seg resolved to literal `C:` which matches no agent
# name, and EVERY path slipped past the filter into the log with absolute
# path (alpha's log had 175 entries — including 36 agent-prefixed — all
# absolute, all wrong). The agent-dir filter underneath this block depends
# on rel_path being the project-relative form ("agents/alpha/foo"), not the
# absolute drive path.
case "$file_path" in
    [A-Za-z]:/*)
        _drive=$(printf '%s' "${file_path%%:*}" | tr '[:upper:]' '[:lower:]')
        file_path="/${_drive}${file_path#*:}"
        ;;
esac

# Convert absolute paths to repo-relative when they land under PROJECT_ROOT.
# Paths outside PROJECT_ROOT (e.g., temp files, sibling repos) stay absolute
# and will fail the neutral-path test below.
case "$file_path" in
    "$PROJECT_ROOT"/*) rel_path="${file_path#$PROJECT_ROOT/}" ;;
    /*) rel_path="$file_path" ;;
    *) rel_path="$file_path" ;;
esac

# Reject paths outside PROJECT_ROOT — iteration-commit only operates in
# PROJECT_ROOT, so cross-repo edits don't need this log.
case "$rel_path" in
    /*)
        # : a path OUTSIDE PROJECT_ROOT is not a neutral file, but on a
        # box whose world sits outside the root it may be a WORLD SCRIPT — the one
        # outside-root class the close-time domain-suite gate must attribute. Record
        # it as a world-script row (absolute `file` + "world_script":true + "rec":2)
        # so own_writes can match it; every other outside-root path is still dropped.
        # WORLD_DIR is the resolved world (MIND_WORLD > .mind-data > local-paths.conf).
        if [ -n "${WORLD_DIR:-}" ]; then
            _ws_dir="$WORLD_DIR/scripts"
            case "$file_path" in
                "$_ws_dir"/*)
                    _ws_rel="${file_path#"$_ws_dir"/}"
                    _ws_esc="${_ws_rel//\\/\\\\}"
                    _ws_esc="${_ws_esc//\"/\\\"}"
                    _ws_mtm=$(FILE_E="$native_path" $PYLAUNCH - 2>/dev/null <<'PYEOF'
import os, sys
try:
    print(int(os.path.getmtime(os.environ["FILE_E"])))
except Exception:
    print(0)
PYEOF
)
                    if [ -n "$_ws_mtm" ] && [ "$_ws_mtm" != "0" ]; then
                        _ws_now=$(date +%Y-%m-%dT%H:%M:%S)
                        _ws_gid=$(executing_goal_id)
                        if [ "$_ws_gid" = "null" ]; then _ws_gid=""; fi
                        _ws_log="$AGENT_DIR/session/uncommitted-edits.jsonl"
                        mkdir -p "$(dirname "$_ws_log")" 2>/dev/null || exit 0
                        printf '{"file":"%s","mtime":%s,"edit_ts":"%s","goal_id":"%s","sid":"%s","world_script":true,"rec":2}\n' \
                            "$file_path" "$_ws_mtm" "$_ws_now" "$_ws_gid" "$session_id" >> "$_ws_log" 2>/dev/null || true
                    fi
                    ;;
            esac
        fi
        exit 0 ;;
esac

# Neutral-path test: skip if first segment is a known agent dir OR if path
# starts with world/ or meta/ virtual prefixes.
top_seg="${rel_path%%/*}"

# Known agent dirs: depends on AGENTS_PARENT_DIR layout.
# Modern (AGENTS_PARENT_DIR=agents): any path under "agents/" is agent-private
# (every dir there has a self.md by construction — /start refuses agent names
# that collide with non-agent siblings under agents/).
# Legacy (AGENTS_PARENT_DIR=""): walk PROJECT_ROOT/*/ for self.md sentinels.
# Before this branch existed, the legacy loop was the only path, and under
# AGENTS_PARENT_DIR=agents it silently never matched — agent-private edits
# under agents/<name>/ landed in the neutral-path log as false-positives
# (alpha's log accumulated 36 such entries before the fix).
is_agent_dir=0
if [ -n "$AGENTS_PARENT_DIR" ]; then
    if [ "$top_seg" = "$AGENTS_PARENT_DIR" ]; then
        is_agent_dir=1
    fi
else
    for d in "$PROJECT_ROOT"/*/; do
        [ -d "$d" ] || continue
        [ -f "$d/self.md" ] || continue
        a=$(basename "$d")
        if [ "$a" = "$top_seg" ]; then
            is_agent_dir=1
            break
        fi
    done
fi

# Virtual prefixes (world/, meta/) are external owned-domain.
case "$rel_path" in
    world/*|meta/*) is_agent_dir=1 ;;
esac

if [ "$is_agent_dir" = "1" ]; then
    exit 0
fi

# File-existence guard: Edit may target a not-yet-created path (Write case
# before content is flushed) — both are still legitimate to record. But a
# deleted path produces no mtime; skip it.
if [ ! -e "$file_path" ]; then
    exit 0
fi

# Get mtime as epoch seconds. py -3 because POSIX `date -r` is not portable
# on Windows Git-Bash and would silently fail.
mtime=$(FILE_E="$native_path" $PYLAUNCH - 2>/dev/null <<'PYEOF'
import os, sys
try:
    print(int(os.path.getmtime(os.environ["FILE_E"])))
except Exception:
    print(0)
PYEOF
)
if [ -z "$mtime" ] || [ "$mtime" = "0" ]; then
    exit 0
fi

now_iso=$(date +%Y-%m-%dT%H:%M:%S)

# Best-effort goal_id: the goal this editing session executes (executing_goal_id above), empty when none.
# A worker Body's claim is its in_flight_bodies.<sid> row ( found every worker row unattributed
# when only in_flight was read). That fix read the row only when in_flight was empty, so while the loop held
# a goal a worker's edits carried the loop's goal, and it keyed the row on MIND_SID; the payload's session
# id is the same claim key, and every hook receives it.
goal_id=$(executing_goal_id)
if [ "$goal_id" = "null" ]; then
    goal_id=""
fi

# Append the record. AGENT_DIR is resolved by _paths.sh.
log_path="$AGENT_DIR/session/uncommitted-edits.jsonl"
mkdir -p "$(dirname "$log_path")" 2>/dev/null || exit 0

# JSON-escape the rel_path (handle backslash + quote in case rare paths slip through).
esc_path="${rel_path//\\/\\\\}"
esc_path="${esc_path//\"/\\\"}"

printf '{"file":"%s","mtime":%s,"edit_ts":"%s","goal_id":"%s","sid":"%s","rec":2}\n' \
    "$esc_path" "$mtime" "$now_iso" "$goal_id" "$session_id" >> "$log_path" 2>/dev/null || true

exit 0
