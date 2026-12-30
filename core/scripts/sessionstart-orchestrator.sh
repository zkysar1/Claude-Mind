#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# Entry sentinel for hook-fire-audit ().
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/sessionstart-orchestrator" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true
# Launch ledger (): count this firing before anything that can fail (see _hook_launch_count.sh). The detached tail the chain
# starts at its end (`--maintenance`, below) is this file started a second time, not a second firing, so it counts nothing.
{ [[ ${1-} != --maintenance ]] && source "${BASH_SOURCE[0]%/*}/_hook_launch_count.sh" && hook_launch_count SessionStart sessionstart-orchestrator; } 2>/dev/null || true

# sessionstart-orchestrator.sh — SINGLE entry point for all SessionStart hooks.
#
# WHY THIS EXISTS
# ---------------
# Claude Code fires hooks listed in settings.json IN PARALLEL, not in
# registration order. Two hooks listed sequentially can complete in either
# order depending on system load. Observed evidence:
#   - 2026-05-12T08:45:54.237  recovery-gate.sh fired
#   - 2026-05-12T08:45:54.370  session-save-id.sh fired  (133ms LATER)
#   - 2026-05-12T09:54:39.943  recovery-gate.sh fired
#   - 2026-05-12T09:54:39.968  session-save-id.sh fired  (25ms LATER)
# (Source: core/logs/hook-fires/ sentinel mtimes.)
#
# When recovery-gate's Path B (state-corruption detection) runs BEFORE
# session-save-id has had a chance to consume the compact-pending breadcrumb
# and restore running-session-id, Path B observes (state=RUNNING,
# running-session-id missing, no stop-requested) and demotes the agent —
# false-positive recovery. zeta 2026-05-12T08:45:54 incident.
#
# This orchestrator REPLACES the parallel-fire registration with a SINGLE
# deterministically-ordered call chain. The previous registrations in
# settings.json (session-save-id.sh + recovery-gate.sh in one array, then
# postcompact-restore.sh + idle-tick.sh in another) all collapse to ONE
# entry pointing at this script.
#
# ORDERING RATIONALE
# ------------------
# 1. session-save-id.sh — establishes runner identity. Consumes the
#    compact-pending breadcrumb (autocompact resume), atomic-writes
#    running-session-id + latest-session-id. Everything downstream depends
#    on this having run first.
#
# 2. recovery-gate.sh — crashed-runner / state-corruption / hung-compact
#    detection. Reads the state established by Step 1. Path B's
#    "running-session-id missing" check is now reliable because Step 1
#    either restored the SID (legit autocompact) or left it absent (genuine
#    corruption). Belt-and-suspenders: Path B ALSO checks compact-pending
#    as a second guard (see recovery-gate.sh:_check_state_corruption).
#
# 3. (source=compact only) postcompact-restore.sh — re-inject context after
#    autocompact. Reads running-session-id to discriminate runner vs
#    observer. Requires Step 1 to have updated it.
#
# 4. (source=compact only) idle-tick.sh — sleep-vs-proceed decision. Reads
#    working memory (blocked_sleep_until). Requires the agent to be
#    resolvable from SID, which Step 1's binding work enables.
#
# Steps 3+4 run right after Step 2.5, the last step they depend on, and ahead
# of every advisory step. Steps 1.5, 0.5, 2.7, 2.75 and 2.8 are DEFINED first, in
# _ss_maintenance, but RUN last, in the detached tail (next section).
#
# THE HOOK TIMEOUT ()
# ------------------------------
# The hook's timeout in .claude/settings.json is a hard ceiling, and a cancelled
# hook delivers NONE of its stdout: the transcript's hook_cancelled record has
# no stdout field at all, so the restore block Steps 3+4 print is lost whole,
# not cut short (rb-907). Measured on a Windows desktop on 2026-11-05: 41 of one
# assistant session's last 45 compaction starts were cancelled at 95-105 s.
# Reordering alone cannot save that output; only finishing inside the budget
# can. So the chain is split in two:
#   - IN THE HOOK: Steps 0, 1, 2, 2.5, then 2.9/3/4 (compact), then the steps
#     whose stdout the session reads: 2.6, 2.65, 2.71, 2.76.
#   - DETACHED, started after the hook's last printing step: the maintenance
#     that prints nothing for the session and writes nothing this chain reads
#     (0.5, 2.7, 2.75, 2.8). They took 29 s of a 60 s resume start in that
#     measurement, 21 s of it Step 0.5's merge-driver drift check.
# Each step appends its wall time to core/logs/sessionstart-steps.jsonl, so a
# cancelled start still shows the last step it finished.
# The timeout is 300 s. It was 95 s: the sum of the four per-hook timeouts this
# script replaced (30+30+20+15), never re-derived as the chain grew, against a
# Claude Code default of 600 s. Right after the split it was 180 s, about 3x a
# typical start (54-69 s by the harness's own clock). A load spike on 2026-11-06
# made every step 2-4x slower: one start took 131 s, and another was cancelled at
# 181 s while it was starting the detached tail, its restore printed and lost. A
# cancel kills the chain where it stands, so 300 s (about 5x a typical start) is
# the ceiling, and it still bounds a hung step. Zak-Code reads the same field.
# test_sessionstart_budget.py pins the floor.
#
# FAIL-OPEN DISCIPLINE
# --------------------
# Each downstream script's own fail-open contract is preserved. The
# orchestrator NEVER exits non-zero — it would block session start otherwise.
# `set -uo pipefail` (NOT -e) so individual command failures surface in
# logs but do not abort the chain.
#
# STDIN HANDLING
# --------------
# Claude Code delivers a single JSON payload on stdin. Downstream scripts
# parse `session_id` and `source` independently. We capture stdin once and
# re-pipe to each downstream call so every script sees the same payload.
# The detached tail's stdin is /dev/null, so it receives the payload, and the
# two fields parsed from it, in SESSIONSTART_* environment variables.
#
# WHAT NOT TO DO (canonical traps)
# --------------------------------
# - Do NOT add parallel execution back. The whole point of this script is
#   serialization. If a downstream script is slow, make IT faster — don't
#   parallelize it with its dependencies. The detached tail is not that: it
#   starts after the chain's last printing step, and a step belongs in it only
#   if the session reads none of its stdout AND nothing in the chain reads what
#   it writes.
# - Do NOT add a "skip session-save-id if recovery-gate already ran"
#   short-circuit. The ordering matters in ONE direction: save-id MUST
#   run before recovery-gate. The reverse skip would silently disable
#   crashed-runner detection.
# - Do NOT remove the postcompact-restore/idle-tick source=compact gate.
#   Those two scripts have observer-protection logic that depends on
#   knowing the SessionStart was triggered by autocompact, not by a fresh
#   terminal.

set -uo pipefail
_SS_PREV="${EPOCHREALTIME:-}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=/dev/null
source "$SCRIPT_DIR/_paths.sh"

# ─── Per-step wall time () ──────────────────────────────────────
# One JSONL line per finished step, appended with builtins only (EPOCHREALTIME,
# printf), so measuring costs no fork. "s" is the step's seconds; "end" and
# "tail" carry the totals. A bash without EPOCHREALTIME (before 5.0) records
# nothing. The detached tail caps the file with cap_log_file (_paths.sh), whose
# marker line is not JSON, so readers skip lines that do not parse.
_SS_LOG="$SCRIPT_DIR/../logs/sessionstart-steps.jsonl"
_SS_T0="${SESSIONSTART_T0:-$_SS_PREV}"
_ss_mark() {  # $1 = step label; $2 = optional start time (default: the previous mark)
    local now="${EPOCHREALTIME:-}" from="${2:-$_SS_PREV}" us
    [ -n "$now" ] && [ -n "$from" ] || return 0
    us=$(( ${now//[.,]/} - ${from//[.,]/} ))
    [ "$us" -ge 0 ] || us=0
    printf '{"ts":"%(%Y-%m-%dT%H:%M:%S)T","sid":"%s","source":"%s","t0":"%s","step":"%s","s":%d.%03d}\n' \
        -1 "${SID:-}" "${SOURCE:-}" "$_SS_T0" "$1" $((us / 1000000)) $(((us % 1000000) / 1000)) \
        >> "$_SS_LOG" 2>/dev/null || true
    _SS_PREV="$now"
}

# ─── The detached tail: maintenance the session never reads ────────────────
# Runs in its OWN process, which the chain's last step starts with Python's
# Popen: CREATE_NO_WINDOW|CREATE_NEW_PROCESS_GROUP on Windows, start_new_session
# elsewhere. That is the idiom of housekeeping-tick.py and abandoned_sessions.py,
# proven from this hook (a tick worker it spawned on 2026-11-05 wrote its record
# 2.5 minutes after its stamp). The tail re-invokes this script with
# --maintenance, so every SessionStart step still lives in this one file. Its
# stdin, stdout and stderr are /dev/null, so the hook's stdout pipe is never
# handed to it and the hook returns without waiting; it then sends its own
# stderr to core/logs/sessionstart-maintenance.log, never /dev/null (guard-1680).
# Each step keeps its own fail-open `|| true`.
_ss_maintenance() {
    # ─── Step 1.5: stale-binding sweep ─────────────────────────────────────
    # It was inline in Step 1, the chain's largest and least predictable step
    # (median 17 s, and 104 s in the start that ran past the 300 s timeout). No
    # step reads its result: stop-hook.sh runs the same sweep at turn ends, so a
    # start could never rely on one having just run. First here to stay ahead of
    # Steps 2.7-2.8, as it was. Its gate skips it when any hook on this box swept
    # within the last 15 min. Its stderr goes to the tail's log (guard-1680).
    CLEANUP_STALE_GATED=1 CLEANUP_STALE_CALLER=sessionstart-orchestrator.sh CLEANUP_STALE_CALLER_SID="$SID" bash "$SCRIPT_DIR/cleanup-stale-bindings.sh" >/dev/null || true
    _ss_mark 1.5

    # ─── Step 0.5: install-git-hooks.sh ────────────────────────────────────
    # Idempotent: ensures core.hooksPath -> core/githooks so the Layer B
    # pre-commit gate (daemon-only drift defense) is active in this clone.
    # Fail-open: a hook-install failure must never block session start.
    # Detached since : its merge-driver drift check took 9-21 s on a
    # Windows desktop, and everything it prints goes to stderr, which a
    # SessionStart hook never shows the session.
    bash "$SCRIPT_DIR/install-git-hooks.sh" || true
    _ss_mark 0.5

    # ─── Step 2.7: housekeeping tick (P1, 2026-08-21) ──────────────────────
    # Per-box temp-purge + scratchpad-GC cadence (housekeeping-tick.py). Assistant
    # boxes never reach iteration-close's productivity-check, so session start is
    # their ONLY cadence surface — this box's whole temp/scratchpad backlog
    # accrued exactly that way. The decide was meant to cost milliseconds; on a
    # Windows desktop it measured 3.2-3.7 s of Python start and 3.8-10.8 s for the
    # whole step (), so it runs here, in the detached tail. When due it
    # stamps and spawns its worker DETACHED. Self-gating (6h marker
    # in <agent>/session/housekeeping-tick-state.json) makes the double wiring
    # with iteration-close a no-op race at worst (idempotent dry-run/find).
    # Subshell-sources _paths.sh for the python3 shim guarantee (CLAUDE.md Python
    # Invocation rule); cygpath for the native-Python file arg. Fail-open + the
    # chain's `|| true` contract: advisory hygiene must never perturb session
    # start (this runs AFTER recovery-gate for the same reason the staleness
    # check does).
    (
      # shellcheck disable=SC1091
      . "$SCRIPT_DIR/_paths.sh" 2>/dev/null || true
      _hk="$SCRIPT_DIR/housekeeping-tick.py"
      command -v cygpath >/dev/null 2>&1 && _hk="$(cygpath -w "$_hk" 2>/dev/null || echo "$_hk")"
      # HK_FILER_SID: this hook carries CLAUDECODE but never MIND_SID, and the tick's
      # detached worker files goals through the subagent write guard. Its `_add_goal`
      # marks only that one call from this id (; subagent-write-census.md).
      _hk_sid="$(printf '%s' "$STDIN_JSON" | python3 -c "import sys,json; print(json.load(sys.stdin).get('session_id',''))" 2>/dev/null || true)"
      # MIND_AGENT from this session's binding (Step 2.9's resolver): without it
      # every session-start tick ran unbound, so its per-agent lanes (A, the temp
      # purge; S, the scratch sweep) never ran on an assistant box. Never
      # MIND_SID: that would mark every write of the run as a subagent's, and
      # the subagent write guard keys on it ().
      _hk_res="$SCRIPT_DIR/_resolve_agent_from_sid.py"
      command -v cygpath >/dev/null 2>&1 && _hk_res="$(cygpath -w "$_hk_res" 2>/dev/null || echo "$_hk_res")"
      _hk_agent=""
      [ -n "$_hk_sid" ] && _hk_agent="$(python3 "$_hk_res" "$_hk_sid" 2>/dev/null | tr -d '\r' || true)"
      env ${_hk_sid:+"HK_FILER_SID=$_hk_sid"} ${_hk_agent:+"MIND_AGENT=$_hk_agent"} \
          python3 "$_hk" --tick --source session-start
    ) >/dev/null 2>&1 || true
    _ss_mark 2.7

    # ─── Step 2.75: history-store vacuum tick () ─────────────────
    # Per-box .history GC cadence. history-vacuum-tick.sh had EXACTLY ONE caller in
    # the tree — iteration-close.sh, inside the reducer-only productivity-check sink
    # — and .history is machine-local BY DESIGN (the tick's own header: "every box
    # vacuums ITS OWN store"), so no reducer and no partner can ever GC a worker
    # box's store. Same structural class as Step 2.7 above,  and :
    # a maintenance capability wired only into the reducer's close path.
    # MEASURED 2026-08-29 from the zakbox1 LXD host: 231 GB of world/.history across
    # 10 Ayoai containers — >=43% of their total container space, a quarter of the
    # physical NVMe — while the one box the vacuum had ever run on was the
    # SMALLEST at 15 GB. The mechanism works; it did not reach the other nine boxes.
    # Session start is the right surface for the same reason Step 2.7 gives, and it
    # fires on SOURCE=compact too, so a long-running worker session keeps ticking at
    # every autocompact instead of only at startup.
    # Scoped CALL to the shared tick (guard-2676), never a reimplementation: the
    # tick owns its 24h gate, per-box lock, archive-before-delete receipt and its own
    # backgrounding, so the inline cost here is one config probe. It writes its
    # verdicts to core/logs/history-vacuum-tick.log, which is why the console output
    # is sunk like its sibling. Fail-open + the chain's `|| true` contract: advisory
    # hygiene must never perturb session start.
    bash "$SCRIPT_DIR/history-vacuum-tick.sh" >/dev/null 2>&1 || true
    _ss_mark 2.75

    # ─── Step 2.8: late close of abandoned Body manifests () ─────
    # A manifest leaves `active` only through its own session's stop hook, so a
    # power-down, an lxc stop or a killed pane leaves it `active` forever and the
    # peer stall probe grades it a live stall forever. Session start is the moment
    # a box that lost sessions is running again, and the box that ran a session is
    # the only one entitled to close it — sessions/ never syncs, so every manifest
    # this scans is this box's own.
    # `--hook` does a cheap local scan and returns; only when another session's
    # manifest still reads `active` or `parked` (: a park whose process
    # died never runs its own expiry) does it spawn the pass DETACHED (the Step 2.7
    # pattern), and that pass waits for THIS session's own harness registry entry
    # before judging anything, so session start never pays for the wait. The pass
    # closes nothing unless the harness registry proves the session gone, and it
    # deletes nothing — see abandoned_sessions.py for the definition of abandoned.
    # Unconditional like Step 2.75: an autocompact resume is also a session start
    # on a box whose other sessions may have died meanwhile. stderr goes to the
    # pass's own log, not /dev/null: both callers of this chain discard console
    # output, so a sunk diagnostic would be invisible (guard-1680).
    (
      # shellcheck disable=SC1091
      . "$SCRIPT_DIR/_paths.sh" 2>/dev/null || true
      _ab="$SCRIPT_DIR/abandoned_sessions.py"
      command -v cygpath >/dev/null 2>&1 && _ab="$(cygpath -w "$_ab" 2>/dev/null || echo "$_ab")"
      mkdir -p "$SCRIPT_DIR/../logs" 2>/dev/null || true
      printf '%s' "$STDIN_JSON" | python3 "$_ab" --hook \
          >/dev/null 2>>"$SCRIPT_DIR/../logs/abandoned-sessions.log"
    ) || true
    _ss_mark 2.8
}

if [ "${1:-}" = "--maintenance" ]; then
    exec 2>>"$SCRIPT_DIR/../logs/sessionstart-maintenance.log"
    STDIN_JSON="${SESSIONSTART_PAYLOAD:-}"
    [ -n "$STDIN_JSON" ] || STDIN_JSON='{}'
    SOURCE="${SESSIONSTART_SOURCE:-}"
    SID="${SESSIONSTART_SID:-}"
    _ss_tail0="$_SS_PREV"
    _ss_maintenance
    _ss_mark tail "$_ss_tail0"
    cap_log_file "$_SS_LOG" 524288 3000
    cap_log_file "$SCRIPT_DIR/../logs/sessionstart-maintenance.log" 524288 3000
    exit 0
fi

# Capture stdin once — each downstream script parses it independently.
STDIN_JSON=$(cat 2>/dev/null || echo "{}")
# Use `py -3` first (always works on Windows, avoids MS Store stub when
# bash-agent-inject PATH shim is not yet active during SessionStart),
# fall back to `python3` on POSIX systems. Per rb-370/guard-335/guard-144.
# ONE parse yields both fields, source on the first line and session_id on the
# second: each Python start costs about 0.6 s on a Windows desktop. Windows
# Python ends each line with CRLF and the substitution trims only the last one,
# so the CRs are stripped: a SOURCE of "compact\r" would skip Steps 3+4.
_SS_FIELDS=$(printf '%s' "$STDIN_JSON" | (py -3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('source','')); print(d.get('session_id',''))" 2>/dev/null || python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('source','')); print(d.get('session_id',''))" 2>/dev/null) || echo "")
_SS_FIELDS="${_SS_FIELDS//$'\r'/}"
SOURCE="${_SS_FIELDS%%$'\n'*}"
SID=""
case "$_SS_FIELDS" in *$'\n'*) SID="${_SS_FIELDS#*$'\n'}" ;; esac
_ss_mark parse

# ─── Step 0: mind-api-start.sh ───────────────────────────────────────────────
# Ensure the runtime daemon is running. Idempotent — no-op if already up.
# Runs FIRST so all downstream scripts (and the agent session that follows)
# have a responsive daemon. Fail-open: daemon failure must not block session
# start; wrapper-layer auto-spawn (rt_ensure_running) is the fallback.
bash "$SCRIPT_DIR/mind-api-start.sh" || true
_ss_mark 0

# ─── Step 1: session-save-id.sh ────────────────────────────────────────────
# Establishes runner identity. Must run before recovery-gate so Path B's
# "running-session-id missing" check is not a false positive during a
# normal autocompact resume.
printf '%s' "$STDIN_JSON" | bash "$SCRIPT_DIR/session-save-id.sh" || true
_ss_mark 1

# ─── Step 2: recovery-gate.sh ──────────────────────────────────────────────
# Crashed-runner / state-corruption / hung-compact detection. Reads state
# established by Step 1.
printf '%s' "$STDIN_JSON" | bash "$SCRIPT_DIR/recovery-gate.sh" || true
_ss_mark 2

# ─── Step 2.5: wm-contamination-check.sh ───────────────────────────────────
# REMEDIAL cross-agent WM contamination detector (sibling to the PREVENTIVE
# sid-collision-check.sh). Runs AFTER session-save-id + recovery-gate so the
# binding is resolvable, BEFORE /prime so a contaminated WM is scrubbed before
# the loop restores loop_state from it. Unconditional (NOT source=compact-gated)
# because residual contamination persists in the WM regardless of how this
# SessionStart was triggered. Daemon-independent (reads files directly) and
# fail-open: a detector failure must never block session start. Its stdout is
# silent on a clean WM, a loud quarantine block on detection.
printf '%s' "$STDIN_JSON" | bash "$SCRIPT_DIR/wm-contamination-check.sh" || true
_ss_mark 2.5

# ─── Steps 3+4: source=compact only ────────────────────────────────────────
# Right after Step 2.5, the last step they depend on, and ahead of every
# advisory step below (): a start the timeout cancels has then at
# least run them, Step 2.9's clear included, though their stdout is lost with
# the rest.
if [ "$SOURCE" = "compact" ]; then
    # ─── Step 2.9: clear the context-reads manifest () ───────────
    # THE GUARANTEED CLEAR. The compaction that just happened evicted file
    # contents from context, so every "already in context" assertion in the
    # tracker is now false: the re-read dedup gate refuses a needed re-read and
    # the skill-dedup gate refuses a needed skill invocation, both silently.
    #
    # WHY HERE AND NOT ONLY IN PreCompact. PreCompact's clear is pre-hoc and
    # cannot be relied on alone — its matcher in settings.json is 'auto', so a
    # manual /compact fires no PreCompact hook at all, and the hook can time out
    # mid-sequence (measured on the filing session: SessionStart reported
    # compact-checkpoint.yaml missing). SessionStart source=compact is the
    # resume event itself: if it does not fire there is no post-compaction turn
    # to protect, so it strictly dominates as the place that must not be missed.
    # It is also the semantically correct moment — clear the manifest BECAUSE
    # the content was evicted, after it was evicted.
    #
    # SOURCE-GATED, and that is load-bearing (guard-404): this runs for compact
    # ONLY, never startup or resume. A startup-side clear would wipe a manifest
    # whose content genuinely IS in context.
    #
    # SESSION-SCOPED, equally load-bearing. --session-id routes through
    # tracker_path(), so a compacting session clears its own
    # sessions/<SID>/body-context-reads.txt () — never another
    # session's. A clear that resolved no session id would hit the agent-wide
    # file instead: a no-op for every session with a per-session dir (the
    #  failure), and a cross-session wipe for any sessions sharing
    # it, the exact thing guard-404 forbids.
    #
    # FIRST in the block, before postcompact-restore, so nothing restore does
    # can be undone by the wipe. Fail-open (`|| true`) and stdout suppressed —
    # this block's other two scripts deliberately keep stdout for the LLM, and a
    # bookkeeping line does not belong in that channel. The session id is the
    # one parsed from stdin at the top.
    _CR_SID="$SID"
    if [ -n "$_CR_SID" ]; then
        _CR_AGENT=$(python3 "$SCRIPT_DIR/_resolve_agent_from_sid.py" "$_CR_SID" 2>/dev/null || echo "")
        if [ -n "$_CR_AGENT" ]; then
            MIND_AGENT="$_CR_AGENT" MIND_SID="$_CR_SID" \
                bash "$SCRIPT_DIR/context-reads-clear.sh" --session-id "$_CR_SID" \
                >/dev/null 2>&1 || true
        fi
    fi
    _ss_mark 2.9

    # postcompact-restore.sh — re-inject context. Writes its restoration
    # output to stdout for the LLM to read. DO NOT swallow stdout.
    printf '%s' "$STDIN_JSON" | bash "$SCRIPT_DIR/postcompact-restore.sh" || true
    _ss_mark 3

    # idle-tick.sh — sleep vs proceed. Also writes ADDITIONAL-CONTEXT
    # directives to stdout. DO NOT swallow stdout.
    printf '%s' "$STDIN_JSON" | bash "$SCRIPT_DIR/idle-tick.sh" || true
    _ss_mark 4

    # held_unit_facts.py — a compaction erases the session's own count of how
    # long it has held its goal (2026-11-19: a worker Body re-read one 72.8 KB
    # record after each of 7 compactions over 8.4 h and never reached its first
    # measurement). It records this compaction and, for a goal held 3 h or more
    # through 3 or more compactions with its record unchanged since the claim,
    # prints those numbers and the rule for a goal that will not fit. Stdout is
    # for the LLM, like Steps 3 and 4; otherwise it prints nothing. Bounded and
    # fail-open; it reads the goal store only when the last claim is 3 h old.
    if [ -n "${_CR_SID:-}" ] && [ -n "${_CR_AGENT:-}" ]; then
        MIND_AGENT="$_CR_AGENT" MIND_SID="$_CR_SID" timeout 40 \
            python3 "$SCRIPT_DIR/held_unit_facts.py" --agent "$_CR_AGENT" --sid "$_CR_SID" \
            2>/dev/null || true
    fi
    _ss_mark 4.5
fi

# ─── Step 2.6: local-backend-staleness-check.sh ────────────────────────────
# Warn when a STORAGE_BACKEND=local clone is behind origin, or when another
# machine pushed recently; on own-cloud, when the clone's framework code is hours
# behind origin (its stores sync through the cloud, its code only through git).
# Under the local backend the git remote is the ONLY
# cross-machine sync point and nothing consulted it at session start; a box was
# measured running two full sessions 457 commits behind, reading every world
# store from a week-stale tree, silently ().
#
# Unconditional, NOT source=compact-gated: staleness is a property of the clone,
# not of how this SessionStart was triggered — a fresh terminal on a stale box is
# exactly the case that went unreported.
#
# Placed AFTER recovery-gate deliberately. It is advisory and must never be able
# to perturb runner identity or crashed-runner detection, so it runs once those
# have settled. It reads nothing they write and writes nothing at all.
#
# Own-cloud boxes take the same throttled fetch. It and iteration-push.sh both skip
# a fetch while FETCH_HEAD is under 10 minutes old, so a loop box that fetched in
# that window pays nothing here. Fail-open by
# construction (no network / no upstream / detached HEAD all exit 0 silently),
# and `|| true` keeps the chain's contract even if the script itself is edited
# badly later.
# Captured, not streamed, so Step 2.65 acts on the verdict printed here: one
# measurement and no second fetch. The text still reaches stdout unchanged.
STALENESS_OUT="$(bash "$SCRIPT_DIR/local-backend-staleness-check.sh" || true)"
[ -z "$STALENESS_OUT" ] || printf '%s\n' "$STALENESS_OUT"
_ss_mark 2.6

# ─── Step 2.65: assistant-resume.sh () ──────────────────────────
# An assistant session whose context continues across a compact or a resume never
# re-reads core/config/modes/assistant.md, so its Session-Start Sync does not run
# again; the check above is warn-only and postcompact-restore.sh skips every
# non-runner. When the verdict captured above says BEHIND, the component prints a
# "RE-SYNC REQUIRED BEFORE YOUR NEXT EDIT" imperative (IDLE assistant sessions
# only). It gates on source=compact|resume itself, so it stays OUTSIDE the
# source=compact block above, which would starve resume (guard-404). Writes
# nothing; fail-open + `|| true` like every step here.
printf '%s' "$STDIN_JSON" | ASSISTANT_RESUME_STALENESS_OUT="$STALENESS_OUT" bash "$SCRIPT_DIR/assistant-resume.sh" || true
_ss_mark 2.65

# ─── Step 2.71: stale-process notice (housekeeping-tick lane F, 2026-11-05) ─
# Lane F writes this machine's stale-process report, and until this step nothing
# read it at session start, so a box that runs only assistant sessions never
# heard about its own orphans (rb-7129). STDOUT IS KEPT, like Step 2.6: the one
# line is for the session, and it appears only when the box's latest report
# lists candidates. The `case` is a cheap filter in front of a 3.2-3.7 s Python
# start (measured 2026-11-05): it skips Python only when the last record reads
# `"candidate_count": 0` in the scanner's json.dumps form, so any other shape
# still reaches the Python, which decides. Reads only; fail-open + `|| true`.
_sr_last="$(tail -n 1 "$SCRIPT_DIR/../logs/stale-scanner-report.jsonl" 2>/dev/null || true)"
case "$_sr_last" in
  ""|*'"candidate_count": 0,'*|*'"candidate_count": 0}'*) ;;
  *)
    (
      # shellcheck disable=SC1091
      . "$SCRIPT_DIR/_paths.sh" 2>/dev/null || true
      _hk="$SCRIPT_DIR/housekeeping-tick.py"
      command -v cygpath >/dev/null 2>&1 && _hk="$(cygpath -w "$_hk" 2>/dev/null || echo "$_hk")"
      python3 "$_hk" --stale-notice 2>/dev/null
    ) || true ;;
esac
_ss_mark 2.71

# ─── Step 2.72: long-path notice (, 2026-12-14) ─────────────────
# On a Windows box with long-path support off, a program that does not ask for
# long paths itself (a plain Python open() among them) cannot open a file whose
# full path is over 260 characters, and a walker that skips what it cannot open
# answers from part of its input with rc 0: the temp cited set lost 120
# knowledge-tree nodes that way and nothing said so. Git Bash shows the registry
# under /proc/registry, so the setting is read with builtins alone, no fork: the
# value file holds the DWORD's raw little-endian bytes, whose first byte is 01
# when the setting is on. A missing value is off, as Windows reads it. No such
# directory (Linux, WSL, macOS): nothing to say. STDOUT IS KEPT, like Step 2.71,
# and it prints only while the setting is off. Fail-open like every step here.
_lp_key="${_lp_key:-/proc/registry/HKEY_LOCAL_MACHINE/SYSTEM/CurrentControlSet/Control/FileSystem}"
if [ -d "$_lp_key" ]; then
    _lp_b=""
    [ -r "$_lp_key/LongPathsEnabled" ] && IFS= read -r -n1 -d '' _lp_b < "$_lp_key/LongPathsEnabled"
    if [ "$_lp_b" != $'\x01' ]; then
        _lp_msg="[long-paths] Long-path support is off on this Windows machine (LongPathsEnabled is not 1)."
        _lp_msg+=" Programs that do not ask for long paths themselves, plain Python file reads among them,"
        _lp_msg+=" cannot open a file whose full path is over 260 characters, and knowledge-tree paths can be"
        _lp_msg+=" longer, so a tool that skips what it cannot open gives an incomplete answer with no error."
        _lp_msg+=" Turning it on needs an administrator, so tell the user: in an admin PowerShell run"
        _lp_msg+=" Set-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem' -Name LongPathsEnabled -Value 1 -Type DWord."
        _lp_msg+=" Programs already running keep the old limit until they restart (a reboot covers it)."
        printf '%s\n' "$_lp_msg"
    fi
fi
_ss_mark 2.72

# ─── Step 2.76: embedding-index session-start tick () ─────────────
# A box that never runs the loop and never serves a retrieve stayed on the token
# baseline for good: embedding-index-freshness.py returns at "no index" from both
# of its other call sites (iteration-close's productivity-check and the daemon's
# /v1/retrieve), so only an operator ever built the first index. --session-start
# does what those may not: with the semantic blend on, the encoder stack
# importable and no index, it claims the attempt atomically and spawns the
# initial build DETACHED; with the stack missing it says so. Either way it prints
# ONE line, and STDOUT IS KEPT HERE ON PURPOSE (Step 2.6 is the precedent): the
# agent sees it at session start, which the daemon's spawn.log never reached.
# stderr goes to the build's own log rather than /dev/null, for Step 2.8's reason
# (guard-1680). Silent when the blend is off or an index exists. Unconditional
# like Steps 2.7-2.8, so SOURCE=compact also reaches it: a long worker session
# can be provisioned after it started. Fail-open + the chain's `|| true`
# contract: a retrieval nicety must never perturb session start.
(
  # shellcheck disable=SC1091
  . "$SCRIPT_DIR/_paths.sh" 2>/dev/null || true
  _ei="$SCRIPT_DIR/embedding-index-freshness.py"
  command -v cygpath >/dev/null 2>&1 && _ei="$(cygpath -w "$_ei" 2>/dev/null || echo "$_ei")"
  mkdir -p "$SCRIPT_DIR/../logs" 2>/dev/null || true
  python3 "$_ei" --session-start 2>>"$SCRIPT_DIR/../logs/embedding-index-update.log"
) || true
_ss_mark 2.76

# ─── Step 2.77: mirror-wedge banner () ───────────────────────────
# MirrorWedgeProbe runs only from the loop watchdog tick, so an assistant or observer
# session on an own-cloud box never learned that its mirror was wedged: tree edits
# froze unseen for ~2 days and a class-(b) wedge alert sat unconsumed for ~32 h.
# mirror-health.sh reads one small streak file (66 ms measured 2026-11-20), so it
# runs on every source. STDOUT IS KEPT, like Step 2.6, but only on rc 1 (wedged or
# pull-failing): healthy (0) and unknown (2) print nothing here. Repair is
# /reconcile-owncloud-conflicts.
# Advisory and read-only; fail-open + `|| true` like every step in this chain.
_mw_rc=0
_mw_out="$(bash "$SCRIPT_DIR/mirror-health.sh" 2>/dev/null)" || _mw_rc=$?
if [ "$_mw_rc" = "1" ] && [ -n "$_mw_out" ]; then
    printf '%s\n' "$_mw_out"
    printf '%s\n' "mirror-health: this box is not exchanging the files named above with the fleet (your edits may not reach it, or peer writes may not reach you) until it is repaired (/reconcile-owncloud-conflicts)."
fi
_ss_mark 2.77

# ─── Start the detached tail () ─────────────────────────────────
# The chain's last step, on every source: _ss_maintenance (Steps 1.5, 0.5, 2.7,
# 2.75, 2.8) runs in its own process, after every step above has printed, so it never
# competes with them and the hook does not wait for it. Python spawns Git Bash by
# ABSOLUTE path, because a bare `bash` from Windows Python resolves System32's
# WSL launcher first (rb-247, rb-12709); one cygpath call converts both paths.
# The spawn's own errors go to the tail's log. Fail-open like every step.
_ss_bash="$BASH"
_ss_self="$SCRIPT_DIR/sessionstart-orchestrator.sh"
if command -v cygpath >/dev/null 2>&1; then
    _ss_paths="$(cygpath -m "$_ss_bash" "$_ss_self" 2>/dev/null || true)"
    case "$_ss_paths" in
        *$'\n'*) _ss_bash="${_ss_paths%%$'\n'*}"; _ss_self="${_ss_paths#*$'\n'}" ;;
    esac
fi
SESSIONSTART_PAYLOAD="$STDIN_JSON" SESSIONSTART_SOURCE="$SOURCE" \
SESSIONSTART_SID="$SID" SESSIONSTART_T0="$_SS_T0" \
python3 -c '
import os, subprocess, sys
kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
      "stderr": subprocess.DEVNULL}
if os.name == "nt":
    kw["creationflags"] = 0x08000000 | 0x00000200   # NO_WINDOW | NEW_PROCESS_GROUP
else:
    kw["start_new_session"] = True
subprocess.Popen(sys.argv[1:], **kw)
' "$_ss_bash" "$_ss_self" --maintenance >/dev/null 2>>"$SCRIPT_DIR/../logs/sessionstart-maintenance.log" || true
_ss_mark spawn
_ss_mark end "$_SS_T0"

exit 0
