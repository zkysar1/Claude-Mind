#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# Entry sentinel for hook-fire-audit () — FIRST executable line,
# bash-builtin only, fail-open. mtime of core/logs/hook-fires/stop-hook
# = last fire of this hook.
{ _HF_DIR="${BASH_SOURCE[0]%/*}/../.." ; [[ -n ${PYTEST_CURRENT_TEST-} ]] || { mkdir -p "$_HF_DIR/core/logs/hook-fires" 2>/dev/null && : > "$_HF_DIR/core/logs/hook-fires/stop-hook" 2>/dev/null ; } ; unset _HF_DIR ; } 2>/dev/null || true
# Launch ledger (): count this firing before anything that can fail (see _hook_launch_count.sh).
{ source "${BASH_SOURCE[0]%/*}/_hook_launch_count.sh" && hook_launch_count Stop stop-hook; } 2>/dev/null || true

# Stop hook — keeps the autonomous loop alive
#
# Gates: allow stop when appropriate (SID mismatch, not RUNNING, stop-loop, pending agents)
# Otherwise: BLOCK unconditionally. No counter. No tiers. No safety valve.
# The user has /stop and Ctrl+C. The hook's job is to keep the loop alive.

# `set -e` deliberately OMITTED. Under -e, a transient append to `$LOG`
# failure (disk full, OneDrive contention, antivirus scan) kills the script
# with a non-zero exit. Claude Code treats non-zero exit as ALLOW → loop dies
# on the very next turn-end. The old comment at the historical line 28-29
# acknowledged this risk but kept -e anyway, betting that "if the filesystem
# is broken, blocking would be worse." That bet is wrong for the random-stops
# problem we are trying to solve: a transient OneDrive lock is NOT a broken
# filesystem, and the cost of one missed log entry is FAR lower than the cost
# of the loop dying. Match session-save-id.sh and recovery-gate.sh's
# convention: -u + pipefail with explicit per-command `|| true` on log
# appends. DO NOT REINTRODUCE `set -e` here — see 2026-05-12 hardening pass.
set -uo pipefail
source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"
# Owning-PROCESS identity predicate, shared with runner-identity-check.sh rather
# than copied (). MUST be sourced AFTER _paths.sh: runner_proc_foreign_live
# calls agent_dir(), which _paths.sh defines (guard-1885). Function definitions
# only — sets no shell options, exports nothing, mutates no paths and calls no
# python, so it is safe to pull into a latency-critical hook. Consumed once, at
# Gate 0b.
# shellcheck source=_runner_proc.sh
source "$CORE_ROOT/scripts/_runner_proc.sh"
# Bounded stdin read (). Function definitions only, like _runner_proc.sh, so it is as safe to pull in on this critical path.
source "$CORE_ROOT/scripts/_hook_stdin.sh"
cd "$PROJECT_ROOT"

# --- Per-step timing instrumentation () ---
# Captures msec-resolution timestamps at each major step. On BLOCK path we emit
# a single JSONL record to core/logs/stop-hook-timing.jsonl. The investigation
# question is WHY 2.1.133 kills hooks at 8.4s when standalone runs are 2.5s —
# without per-step timings we can't localize which step ballooned. Cheap (5
# timestamp captures) and runs unconditionally, but only emits on BLOCK path
# (the slow case we're investigating). Fail-open: any timing-write failure must
# not block the BLOCK decision.
_T0=$(date +%s%3N)

# --- Audit log (persistent across sessions — diagnose why sessions die) ---
# NOTE: Under set -e, a failed >> append kills the script (= fail open, allows stop).
# This is acceptable — if the filesystem is broken, blocking would be worse.
# 2026-05-19 (plan v1 step 0.15-0.16): relocated from PROJECT_ROOT/ to
# core/logs/ canonical telemetry sink. `mkdir -p` makes the first-call write
# safe on a fresh deployment. Legacy paths still readable by analysis scripts
# during transition (see stop-hook-analyze.sh, runner-recent-block.sh).
mkdir -p "$PROJECT_ROOT/core/logs" 2>/dev/null || true
LOG="$PROJECT_ROOT/core/logs/stop-hook.log"
TIMING_LOG="$PROJECT_ROOT/core/logs/stop-hook-timing.jsonl"

# --- Log rotation (2026-05-19, plan v1 step 0.5) ---
# Cap LOG and TIMING_LOG at ~500 KB each by truncating to the last 1000 lines.
# Without rotation the LOG grew to 434 KB and would keep growing forever —
# consumers tail recent records, so older entries have zero practical value
# once a session has aged out. 1000 lines preserves multi-day BLOCK history
# for diagnosis. Truncation uses tail+mv (race-tolerant — only one stop hook
# fires per turn-end). Truncation failure is swallowed so it never blocks the
# BLOCK decision (the hook's primary job).
for _RFILE in "$LOG" "$TIMING_LOG"; do
    [ -f "$_RFILE" ] || continue
    _RSIZE=$(stat -c%s "$_RFILE" 2>/dev/null || echo 0)
    if [ "$_RSIZE" -gt 500000 ]; then
        _RTMP="$_RFILE.rot.$$"
        tail -n 1000 "$_RFILE" > "$_RTMP" 2>/dev/null && mv "$_RTMP" "$_RFILE" 2>/dev/null || rm -f "$_RTMP" 2>/dev/null || true
    fi
done
unset _RFILE _RSIZE _RTMP

# --- Read stdin ONCE (sole Stop hook — no stdin sharing, no race) ---
# Bounded (, rb-1568): a Stop event whose stdin never reaches EOF used to park this hook in `cat` until the harness grant (60 s)
# killed it. 8 s sits strictly under that grant; on a trip STDIN_JSON is empty and the gate=no-sid ALLOW below is the outcome.
hook_stdin_read STDIN_JSON 8

# --- Resolve a working Python launcher ONCE (, rb-370/guard-335) ---
# Every $PY site below (the SID extraction first, then insight capture,
# body-manifest, trailing-text detector, decision payload, timing) used a BARE
# `py -3`. On any Linux host with NO `py` shim (foxtrot 2026-07-14: WSL/Ubuntu,
# no shim installed) that is command-not-found; the trailing `2>/dev/null ||
# echo ""` swallowed it, HOOK_SID came back empty, the hook logged
# `ALLOW gate=no-sid` and the stop hook — the loop's life support — silently
# became a no-op, so the loop died on its first text-death and STAYED dead with
# no alarm. Resolve py-3-then-python3 ONCE here (test-execute, so a
# present-but-broken `py` still falls through), then use "$PY" at every site.
# Matches the established idiom in bring-up-doctor.sh / permissions-add.sh.
# The python3 fallback is what makes a fresh Linux deploy (WSL, new container,
# seed plant, transplant land) boot with a LIVE stop hook instead of a dead one.
# Placed here — before the SID extraction, which runs on EVERY hook invocation ahead of
# any gate — so the resolver is never wasted on an early-exit ALLOW path.
PY=""
if command -v py >/dev/null 2>&1 && py -3 -c "pass" >/dev/null 2>&1; then PY="py -3"
elif command -v python3 >/dev/null 2>&1 && python3 -c "pass" >/dev/null 2>&1; then PY="python3"
fi

# --- Resolve agent for THIS session (not from shared files) ---
# .active-agent-$SID is the only per-session binding; written by /start.
# No shared-file fallback exists — that path was retired with the bridge file
# (rb-386). Use the per-session binding directly.
HOOK_SID=$(printf '%s' "$STDIN_JSON" | $PY -c "import sys,json; print(json.load(sys.stdin).get('session_id',''))" 2>/dev/null || echo "")

# Can't identify this session — don't risk blocking the wrong window
if [ -z "$HOOK_SID" ]; then
    echo "$(date +%Y-%m-%dT%H:%M:%S) ALLOW gate=no-sid" >> "$LOG" 2>/dev/null || true
    # LOUD degradation signal (). gate=no-sid = the SID could not be
    # extracted, so the stop hook (the loop's life support) is a NO-OP this fire
    # and CANNOT force the Skill(aspirations) re-entry — the loop dies silently
    # on its next text-only turn-end (foxtrot 2026-07-14 ran dead for HOURS this
    # way; the only trace was a log line nobody reads). Emit to STDERR so it
    # surfaces in the Claude Code pane immediately. STDERR, not a per-agent
    # session-signal file, because the agent is UNRESOLVABLE here — resolution
    # needs the very SID we just failed to extract. Does NOT change the
    # fail-open ALLOW (blocking the wrong window is the worse hazard — HARD
    # CONSTRAINT of ); it only makes the silent degradation loud.
    echo "[stop-hook] DEGRADED gate=no-sid: session_id could not be extracted from the Stop event — the stop hook is a NO-OP this fire and CANNOT keep the autonomous loop alive; the loop will die on its next text-only turn-end with no other alarm. Likely cause: no Python launcher (py/python3) resolvable in the hook env, or malformed Stop-event JSON. Fix the launcher / hook env (see g-115-2205, g-115-2204)." >&2
    exit 0
fi

HOOK_AGENT=""

# Phase 2.6 binding (preferred): agents/<name>/sessions/<SID>/binding.yaml.
# Added 2026-05-20 — previously this script only checked the legacy
# .active-agent-<SID> file at PROJECT_ROOT, which /start no longer writes
# after Phase 2.6. Every autonomous session post-Phase-2.6 was therefore
# unresolvable at stop-hook time → ALLOW gate=no-agent → loop dies on
# first turn-end (observed 2026-05-20, alpha/bravo/charlie/delta/zeta
# all stopping mid-iteration). The Phase 2.6 dir name IS the SID, so the
# agent name is just the parent path segment — pure-bash glob, no file
# read needed.
for _BF in "$PROJECT_ROOT/${AGENTS_PARENT_DIR}"/*/sessions/"$HOOK_SID"/binding.yaml; do
    [ -f "$_BF" ] || continue
    # Extract <name> from .../agents/<name>/sessions/<SID>/binding.yaml
    _BD="${_BF%/sessions/*}"
    HOOK_AGENT="${_BD##*/}"
    break
done

# Legacy fallback: .active-agent-<SID> at PROJECT_ROOT (pre-Phase-2.6).
# Still relevant during the migration window — sessions started before
# Phase 2.6 cutover have this file, not the Phase 2.6 binding.yaml.
if [ -z "$HOOK_AGENT" ] && [ -f "$PROJECT_ROOT/.active-agent-$HOOK_SID" ]; then
    HOOK_AGENT=$(cat "$PROJECT_ROOT/.active-agent-$HOOK_SID" 2>/dev/null | tr -d '\r\n')
fi

# Do NOT fall back to $AGENT_NAME from _paths.sh here. _paths.sh resolves
# via MIND_AGENT env, which may be unset at hook time. Historically a
# shared-file fallback caused cross-agent contamination (a terminal whose
# binding file was missing silently adopted another agent's identity and
# was told to run that agent's aspirations loop; rb-386). Strict-match via
# binding file OR reverse-lookup is the only safe path. If neither resolves,
# exit 0 with gate=no-agent — identical to the canonical resolver's
# contract in _resolve_agent_from_sid.py and idle-tick.sh.

# Reverse-lookup fallback + RESOLUTION_GAP defense in ONE pass.
# Single scan of agents/*/session/running-session-id files: (a) try to
# match THIS SID to identify the agent, (b) build _LIVE_SIDS list of
# OTHER running agents for the defense-layer diagnostic if (a) fails.
# Glob path uses $AGENTS_PARENT_DIR (exported by sourced _paths.sh) so
# a future rename of the agents-parent dir updates this glob via the
# single sync constant — same failure mode the 2026-05-20 incident
# demonstrated for hardcoded paths.
if [ -z "$HOOK_AGENT" ]; then
    _LIVE_SIDS=""
    for _RSF in "$PROJECT_ROOT/${AGENTS_PARENT_DIR}"/*/session/running-session-id; do
        [ -f "$_RSF" ] || continue
        _RSID=$(cat "$_RSF" 2>/dev/null | tr -d '\r\n')
        [ -n "$_RSID" ] || continue
        _RAGENT=$(basename "$(dirname "$(dirname "$_RSF")")")
        if [ "$_RSID" = "$HOOK_SID" ]; then
            HOOK_AGENT="$_RAGENT"
            # Self-heal: recreate the legacy binding so next time is O(1)
            # (Phase 2.6 binding.yaml is the canonical write path; the
            # legacy file is kept here only as a cheap second-tier cache.)
            echo "$HOOK_AGENT" > "$PROJECT_ROOT/.active-agent-$HOOK_SID"
            # Don't break — finish building _LIVE_SIDS for parity with
            # the defense diagnostic. Cost is bounded by agent count.
            # (Defense path doesn't fire when HOOK_AGENT is set, but
            # keeping the full scan symmetric means future readers don't
            # wonder why _LIVE_SIDS is partial on match.)
        fi
        _LIVE_SIDS="$_LIVE_SIDS $_RAGENT:$_RSID"
    done

    # No agent resolved through any tier — nothing to BLOCK for.
    # DEFENSE LAYER (added 2026-05-20 after Phase 2.5.D + 2.6 silent-loss
    # incident): if _LIVE_SIDS is non-empty, OTHER agents are running but
    # THIS SID couldn't be resolved — likely indicator the resolver tiers
    # are broken for a new layout. Log loudly so the next investigator
    # has the evidence within one hook fire instead of waiting for 100%
    # of agents to silently stop.
    if [ -z "$HOOK_AGENT" ]; then
        # START-UNBOUND HOLD (). A worker Body whose /start turn ends
        # before its binding write lands here, and nothing below can hold it
        # again: it stops after every turn. Hold such a session at most twice,
        # counted from this log, when start_unbound_hold.py names the agent its
        # newest /start was for. That helper reads only the Stop input and the
        # transcript, so it works with no binding (rb-8708), and it answers only
        # for a Stop input that carries `iterations`, which Claude Code's lacks:
        # an interactive terminal keeps the plain ALLOW below. The reason names
        # no skill call, so the harness does not deliver a skill body with it.
        _SU_AGENT=""
        case "$STDIN_JSON" in
            *'"iterations"'*)
                if [ -n "$PY" ]; then
                    _SU_AGENT="$(printf '%s' "$STDIN_JSON" | $PY "$CORE_ROOT/scripts/start_unbound_hold.py" 2>>"$LOG" || true)"
                    _SU_AGENT="${_SU_AGENT#hold }"
                    case "$_SU_AGENT" in ''|*[!a-z0-9-]*) _SU_AGENT="" ;; esac
                fi ;;
        esac
        if [ -n "$_SU_AGENT" ] && [ -d "$(agent_dir "$_SU_AGENT")" ]; then
            _SU_N=$(grep -cF "BLOCK gate=start-unbound sid=$HOOK_SID " "$LOG" 2>/dev/null || true)
            case "$_SU_N" in ''|*[!0-9]*) _SU_N=0 ;; esac
            if [ "$_SU_N" -lt 2 ]; then
                _SU_N=$((_SU_N + 1))
                echo "$(date +%Y-%m-%dT%H:%M:%S) BLOCK gate=start-unbound sid=$HOOK_SID agent=$_SU_AGENT hold=$_SU_N" >> "$LOG" 2>/dev/null || true
                # Name the mode asked for (): a home's Mind held here read "reader", the
                # answer for NO mode file, finished the start in that mode and stood idle, billed.
                _SU_MODE="$(printf '%s' "$STDIN_JSON" | $PY "$CORE_ROOT/scripts/start_unbound_hold.py" --asked-mode 2>>"$LOG" || true)"
                case "$_SU_MODE" in
                    reader|assistant|autonomous) _SU_MODE=" The mode it asked for is $_SU_MODE, whatever session-mode-get.sh answers: with no mode on disk that script says reader." ;;
                    *) _SU_MODE="" ;;
                esac
                printf '{"decision": "block", "reason": "%s"}\n' \
                    "START NOT FINISHED (g-375-223): this session ran /start $_SU_AGENT and is not bound: it has no binding.yaml under agents/$_SU_AGENT/sessions/. No stop hook holds an unbound session, so a worker Body stops here for good. If /start displayed a refusal or a HALT, that stop is deliberate: end the turn again. Otherwise continue /start from the step it stopped at, with tool calls, not a text reply. On a worker Body the whole worker branch is ONE Bash call with a 600000 ms timeout: bash core/scripts/start-join-worker.sh --agent $_SU_AGENT; echo JOIN_RC=\$? and then, after JOIN_RC=0, load the worker-loop skill.$_SU_MODE Hold $_SU_N of 2."
                unset _LIVE_SIDS _RSF _RSID _RAGENT _SU_AGENT _SU_N _SU_MODE
                exit 0
            fi
        fi
        unset _SU_AGENT _SU_N
        if [ -n "$_LIVE_SIDS" ]; then
            echo "$(date +%Y-%m-%dT%H:%M:%S) ALLOW gate=no-agent-RESOLUTION_GAP sid=$HOOK_SID live_sids=$_LIVE_SIDS" >> "$LOG" 2>/dev/null || true
        else
            echo "$(date +%Y-%m-%dT%H:%M:%S) ALLOW gate=no-agent sid=$HOOK_SID" >> "$LOG" 2>/dev/null || true
        fi
        unset _LIVE_SIDS _RSF _RSID _RAGENT
        exit 0
    fi
    unset _LIVE_SIDS _RSF _RSID _RAGENT
fi

HOOK_AGENT_DIR="$(agent_dir "$HOOK_AGENT")"

# --- Read runner-token (framework-owned UUID for SID-collision audit) ---
# 2026-05-12 hardening Tier 3a. Logged in every BLOCK / sid-mismatch ALLOW so
# a Claude Code SID collision shows up as "same SID, different runner_token"
# in core/logs/stop-hook.log. WITHOUT this signal, the 2026-05-12 zeta-bravo cross-
# binding was invisible until forensic analysis. Read-only; empty token logs
# as "runner_token=" (clean signal that the agent started before tokens were
# introduced, OR token-write failed at /start).
RUNNER_TOKEN_LOG=""
if [ -f "$HOOK_AGENT_DIR/session/runner-token" ]; then
    RUNNER_TOKEN_LOG=$(cat "$HOOK_AGENT_DIR/session/runner-token" 2>/dev/null | tr -d '\r\n')
fi

# --- Insight capture (non-critical — must not affect blocking decision) ---
printf '%s' "$STDIN_JSON" | MIND_AGENT="$HOOK_AGENT" $PY "$CORE_ROOT/scripts/capture-insights.py" 2>/dev/null || true
_T_AFTER_INSIGHTS=$(date +%s%3N)

# --- Housekeeping: stale session files + legacy artifacts ---
# DO NOT REMOVE the touch — refreshes own-binding mtime so observer modes
# (assistant/reader) which emit no other liveness signal aren't deleted by
# the helper below. See cleanup-stale-bindings.sh OBSERVER-MODE NOTE.
touch -c "$PROJECT_ROOT/.active-agent-$HOOK_SID" 2>/dev/null || true
# A closing worker turn skips the sweep (): it can wait on the shared store,
# and the Body close below needs this hook's 60 s. The sweep is per box and gated, so
# another turn end runs it.
[ -f "$HOOK_AGENT_DIR/sessions/$HOOK_SID/body-closing" ] || \
    CLEANUP_STALE_GATED=1 CLEANUP_STALE_CALLER=stop-hook.sh CLEANUP_STALE_CALLER_SID="$HOOK_SID" bash "$CORE_ROOT/scripts/cleanup-stale-bindings.sh" 2>/dev/null || true
rm -f "$PROJECT_ROOT/.stop-hook-stdin.json"
_T_AFTER_HOUSEKEEPING=$(date +%s%3N)

# running-session-id is set by /start (autonomous mode) and kept in sync by
# session-save-id.sh (on compact). Read it up front; Gate 0 itself now runs
# AFTER the per-Body branch below.
RUNNER_FILE="$HOOK_AGENT_DIR/session/running-session-id"
RUNNER_SID=""
# Conditional read so a box with NO runner file still spawns no subprocess here
# (the dormant-case guarantee the per-Body block documents). `set -e` is NOT in
# effect (`set -uo pipefail`, L25) so the failing test is not fatal, and
# RUNNER_SID is pre-initialised because `set -u` IS.
[ -f "$RUNNER_FILE" ] && RUNNER_SID=$(cat "$RUNNER_FILE" 2>/dev/null | tr -d '\r\n' || echo "")

# --- Per-Body branch — HOISTED ABOVE Gate 0's early exit () ---
# WHY IT MOVED. The Phase 2B close producer and the worker resurrection net
# below were BOTH nested inside the sid-MISMATCH branch, reachable only when
# running-session-id EXISTS. A cross-box worker on a remote-reducer box
# deliberately has NO local running-session-id, so every worker turn-end hit
# Gate 0's `exit 0` first and got NEITHER. Measured (soak #2, 2026-08-05, SID
# 5c55002c): three consecutive worker turn-ends logged ALLOW gate=no-runner —
# two were mid-loop text-deaths this net exists to BLOCK (the worker survived
# only on ~600s deadman wakeups), and the third was a GENUINE close whose
# learning payload was stranded (manifest left body_state=active, zero staging).
# Soak #1 passed only because that box still carried ex-reducer residue — a
# stale local running-session-id — which made the mismatch branch reachable BY
# ACCIDENT; cleaning the residue (correct) removed the accident.
#
# This is rb-662(1) in bash: a SINGLE-SIGNAL trigger (the per-Body WM fork
# signature) was wired INSIDE an AGGREGATE gate (runner-file-exists AND
# sid-differs), which silently drops the single-signal-only path. The remedy it
# prescribes is exactly this — hoist above the aggregate gate and keep a
# signal-level guard (`[ -f "$_BODY_WM" ]`, unchanged below).
#
# The guard is the UNION of the two non-reducer cases and NOTHING more:
#   no runner file            -> cross-box worker      (the newly-covered case)
#   runner file, SID differs  -> today's sid-mismatch  (unchanged)
#   runner file, SID matches  -> the REDUCER: NOT taken. Its own perpetuity
#                                layers own that turn-end, and a worker-net
#                                BLOCK here would hand it the wrong re-entry
#                                skill (Skill(worker-loop) vs Skill(aspirations)).
#   runner file present but EMPTY -> NOT taken, exactly as before. The `-n`
#                                test is preserved DELIBERATELY: this fix adds
#                                the no-file case without changing the
#                                empty-file case it was not scoped to touch.
# Cost on a box that never forked a Body: one extra bash file test, zero py-3.
if [ ! -f "$RUNNER_FILE" ] || { [ -n "$RUNNER_SID" ] && [ "$HOOK_SID" != "$RUNNER_SID" ]; }; then
    # --- Phase 2B producer (, refines ): close a worker Body on a
    # GENUINE close ---
    # This session is NOT the runner (sid-mismatch). If it is a forked non-reducer
    # WORKER Body — i.e. it has a per-Body WM file (only non-reducer workers fork;
    # the reducer and observers never do) — AND it has written a `body-closing`
    # sentinel signalling its loop GENUINELY terminated (no more work / final
    # STOP), flip its manifest active->closed-pending-merge so the reducer's next
    # aspirations-consolidate Step -1 (body-merge generalize-down) merges its WM
    # back. The sentinel is the Phase-2 refinement of 's "first not-runner
    # turn-end" heuristic: a worker doing MULTIPLE work-units across turns must NOT
    # be queued for merge after turn 1 (that would lose turns 2+ of divergence —
    # the reducer merges + marks `merged`, then later turns diverge into a
    # now-merged manifest the sessions-pass never revisits). The bash pre-guard
    # ([ -f WM ] AND [ -f sentinel ]) keeps the dormant single-runner case at ZERO
    # py-3 calls (no sentinel ever exists there) and collapses the prior
    # read+set-state pair into ONE delegated, unit-tested call
    # (body-manifest.close_body_on_genuine — re-checks state, marks only an active
    # Body, and consumes the sentinel so a re-fire cannot re-mark). FAIL-OPEN:
    # never affects the (already-decided) ALLOW below. Design SSOT: tree node
    # mind-engine-identity-bridge.
    _BODY_WM="$HOOK_AGENT_DIR/sessions/$HOOK_SID/working-memory.yaml"
    _CLOSE_SENTINEL="$HOOK_AGENT_DIR/sessions/$HOOK_SID/body-closing"
    if [ -f "$_BODY_WM" ] && [ -f "$_CLOSE_SENTINEL" ]; then
        # Logged BEFORE the close: a hook cancelled inside it otherwise leaves no
        # trace at all ().
        echo "$(date +%Y-%m-%dT%H:%M:%S) BODY-CLOSE-START sid=$HOOK_SID agent=$HOOK_AGENT" >> "$LOG" 2>/dev/null || true
        _CLOSE_RESULT=$($PY "$CORE_ROOT/scripts/body-manifest.py" close-body-on-genuine --sid "$HOOK_SID" --agent "$HOOK_AGENT" 2>/dev/null || echo "")
        echo "$(date +%Y-%m-%dT%H:%M:%S) BODY-CLOSE sid=$HOOK_SID agent=$HOOK_AGENT genuine-close result=$_CLOSE_RESULT" >> "$LOG" 2>/dev/null || true
        # -d: a worker claims through the SAME contract the reducer uses
        # (aspirations-claim.sh, worker-loop Phase 2), and that claim WRITES
        # team-state in_flight — but the worker loop STOPS at Phase 4 and never
        # runs iteration-close do_verify Step 3, the only place the normal
        # path clears it. recovery-gate.sh's clear (via session-manifest-clear.sh,
        # rb-671) fires only behind its 6-condition zombie AND-gate, which a
        # CLEANLY-closed worker never trips; stranded-claim-sweep enumerates
        # status=in-progress only, so a worker that COMPLETED its goal is invisible
        # to it. Gated on a GENUINE close (marked*) so a between-turns turn-end
        # never clears — and the helper itself refuses unless the goal's
        # claimed_by_sid matches THIS Body, because in_flight is agent-keyed with
        # no sid and an unconditional clear would blank a live REDUCER's row.
        # Runs only inside the existing worker-only guard, so the dormant
        # single-runner case still pays ZERO extra py-3 calls. FAIL-OPEN.
        case "$_CLOSE_RESULT" in
            marked|marked-push-failed)
                # stderr -> the log, NOT /dev/null ( defect B). The
                # helper catches broadly and prints {"verdict":"error"} on
                # stdout, so ordinary runtime failures are already visible; what
                # was being eaten is everything UPSTREAM of that handler — a bad
                # $PY resolution, an ImportError on _rt, a syntax error — which
                # writes only to stderr and left `result=` empty. On a hook path
                # nobody watches, a permanently-broken invocation then looks
                # exactly like a clean nothing-to-clear run
                # (verify-before-assuming Rule 4: a silenced command is ZERO
                # signals, not one).
                _IF_RESULT=$($PY "$CORE_ROOT/scripts/worker_close_in_flight_clear.py" --agent "$HOOK_AGENT" --sid "$HOOK_SID" 2>>"$LOG" || echo "")
                echo "$(date +%Y-%m-%dT%H:%M:%S) BODY-CLOSE-INFLIGHT sid=$HOOK_SID agent=$HOOK_AGENT result=$_IF_RESULT" >> "$LOG" 2>/dev/null || true
                unset _IF_RESULT
                ;;
        esac
        unset _CLOSE_RESULT
    elif [ -f "$_BODY_WM" ]; then
        # --- Worker-body resurrection net () ---
        # Chosen over the ScheduleWakeup analog; the rejected option and the
        # measurement behind the choice are recorded in the goal + rb.
        #
        # The reducer has THREE perpetuity layers (terminal Skill re-entry +
        # this hook's unconditional BLOCK + the deadman ScheduleWakeup). A
        # worker had exactly ONE: the Phase 5 Skill(worker-loop) re-entry added
        # 2026-08-03 (aa4b8de8a). A text-death between work units — the
        # rb-629/guard-454 class the reducer survives precisely BECAUSE of the
        # BLOCK below — silently ended an unattended worker, because Gate 0
        # ALLOWs every sid-mismatched turn-end. This branch is that missing net.
        #
        # WHY HERE AND NOT A NEW GATE: every discriminator is already computed
        # two lines up. `_BODY_WM` is the fork signature — only non-reducer
        # workers fork a per-Body working-memory.yaml; the reducer and observers
        # never do (see the Phase 2B comment above, which already relies on
        # exactly this). So the observer-trap risk the goal names is excluded
        # STRUCTURALLY, not heuristically. Verified on this box: the reducer
        # session has body-manifest.yaml and NO per-session working-memory.yaml.
        #
        # THE ELIF IS LOAD-BEARING: a GENUINE close (body-closing sentinel
        # present) takes the branch above and still reaches the ALLOW, so the
        # close path can never be trapped. `body-closing` is therefore also the
        # per-worker escape hatch — no new sentinel was invented for it.
        #
        # SAFETY VALVES (guard-1813 — a refusal is not side-effect-free):
        #   1. body-closing present  -> branch above, ALLOW (genuine close)
        #   2. stop-requested set    -> ALLOW (user asked the agent to stop).
        #      TWO files, TWO gate names: the AGENT-WIDE session/stop-requested,
        #      and the SESSION-SCOPED sessions/<SID>/stop-requested written by
        #      /stop Step 0.6 (). The worker short-circuit is FORBIDDEN
        #      to write the agent-wide one — that would stop the reducer on
        #      another machine — so until the session-scoped file existed, the one
        #      actor that needed this valve was structurally barred from firing
        #      it and EVERY worker /stop BLOCKed at turn-end. The only escape was
        #      hand-writing body-closing, which closed the Body as a side effect
        #      of ending the turn (guard-4900). Since 2026-10-07 /stop closes the
        #      worker on purpose, as its LAST step after releasing its claims
        #      (core/config/rationale/worker-stop-close.md).
        #   3. no per-Body WM        -> not a worker; reducer/observer untouched
        #   4. manifest body_state already closed -> ALLOW (the Body closed in
        #      a PRIOR turn; see the worker-net-body-closed branch below)
        # Cost when no worker has ever forked (measured: 0 on this box across
        # 572 hook decisions) is ONE bash file test — no py-3 call, matching the
        # dormant-case guarantee the Phase 2B block above already documents.
        # Direct file test, NOT session-signal-exists.sh: MIND_AGENT is not
        # exported until AFTER Gate 0 (see the export comment below), so the
        # wrapper would resolve the agent from an env this hook has not set yet
        # — the guard-1742 class, where a hand-run shell has the var and the
        # real caller does not. $HOOK_AGENT_DIR is already resolved here and
        # names the same file the wrapper reads, so the test is both cheaper
        # and correct. Same style as _BODY_WM / _CLOSE_SENTINEL above.
        if [ -f "$HOOK_AGENT_DIR/session/stop-requested" ]; then
            echo "$(date +%Y-%m-%dT%H:%M:%S) ALLOW gate=worker-net-stop-requested sid=$HOOK_SID agent=$HOOK_AGENT" >> "$LOG" 2>/dev/null || true
        elif [ -n "$HOOK_SID" ] && [ -f "$HOOK_AGENT_DIR/sessions/$HOOK_SID/stop-requested" ]; then
            # SESSION-SCOPED user stop (). Written by /stop Step 0.6 for
            # THIS SID only, so stopping one box never reaches the reducer's
            # Phase -1.4 on another machine — the whole point of the short-circuit.
            #
            # A SEPARATE BRANCH WITH ITS OWN GATE NAME, deliberately — NOT an extra
            # -f OR'd into the test above. The park-valve comment immediately below
            # records what sharing one gate name cost: two mechanisms emitting
            # `worker-net-body-parked` left the log unable to say which one fired.
            #
            # Keyed on $HOOK_SID, so it cannot leak to a sibling: a stop typed on
            # box A leaves box B's worker Body fully netted. FAIL-SAFE if /stop
            # never writes it (an LLM-elected step, guard-399) — the valve simply
            # does not fire and the pre-existing BLOCK stands, which is today's
            # behaviour, so a skipped write cannot un-net a live worker.
            echo "$(date +%Y-%m-%dT%H:%M:%S) ALLOW gate=worker-net-stop-requested-session sid=$HOOK_SID agent=$HOOK_AGENT" >> "$LOG" 2>/dev/null || true
        elif grep -Eq "^body_state: '?parked'?[[:space:]]*$" \
                "$HOOK_AGENT_DIR/sessions/$HOOK_SID/body-manifest.yaml" 2>/dev/null; then
            # THIS IS THE ONE PARK VALVE ( reducer ruling, 2026-08-17,
            # zeta holding the runner claim on a fleet box). A second valve keyed on a
            # `body-parked` FILE with a 70-minute freshness bound briefly existed
            # further down this chain — built concurrently for  by two
            # Bodies that could not see each other, git-auto-merged CLEANLY so
            # nothing announced the collision. Both emitted THIS gate name from
            # different predicates, so the log could not say which mechanism
            # parked a Body. The sentinel valve was removed, not left inert.
            #
            # WHY THE MANIFEST WON, measured rather than argued: (a) nothing ever
            # wrote the sentinel file — the valve was unreachable in production
            # from the day it landed (positive control: `body-closing`, the
            # sibling sentinel, has six producers); (b) its stated reason to
            # exist — "worker-loop Phase -0 refuses any state but 'active', so a
            # parked Body must stay 'active' or it can never resume" — was true
            # when written and is now FALSE: Phase -0 keys on the CLOSED SET, and
            # worker-loop/SKILL.md says so explicitly ("NOT merely 'not active',
            # since `parked` is non-active and resumable"); (c) the whole park
            # lifecycle is already written against the manifest — worker-loop
            # calls `body-manifest.py park` / `resume` / `park-expired`, and
            # `deadman-directive.sh` branches on `body_state: parked` as
            # RESUMABLE. The manifest is also externally legible to Phase -0, the
            # deadman prompt and the fleet sweeper, which is 's
            # constraint 2; a file only this hook reads is not.
            #
            # THE 70-MINUTE BOUND WAS DELIBERATELY NOT PORTED, and this is the
            # part worth carrying: the two bounds measure DIFFERENT CLOCKS, so
            # "port it" was never well-defined. The sentinel's mtime measured
            # TIME SINCE LAST POLL (a live park re-touched the file every cycle)
            # — a liveness clock. `parked_at` measures TOTAL PARK DURATION and is
            # deliberately preserved across re-parks (body-manifest.py), so
            # it is a patience cap. Copying 70 minutes onto the patience cap
            # would force-close a correctly-waiting Body after roughly ONE poll
            # cycle, because the park wakeup is armed at 3600s: a 70-minute cap
            # leaves ten minutes of margin. That converts every park into a
            # close, which is the exact outcome  exists to prevent.
            # Park already expires by AGE via `park-expired` (parked_at vs
            # PARK_MAX_HOURS=60.0), so the ruling's literal ask was already
            # satisfied; what was declined is SHORTENING it. The liveness clock
            # is a real second axis and is not free here — see rb/guard from
            #  and the follow-up Idea goal.
            #
            # 5th safety valve (): a PARKED Body's turn-end is
            # legitimate and must not be trapped. A park is what a worker does
            # when its reducer is gone — it holds an armed re-poll wakeup and
            # ends the turn deliberately, having written NO body-closing
            # sentinel (it intends to resume, so it must never be queued for
            # merge). Without this valve every one of those turn-ends hits the
            # BLOCK below, whose instruction WAS (until ) "write the
            # body-closing sentinel and end the turn" — which would durably CLOSE
            # the Body and defeat the entire point of parking. This was the open
            # implementation risk the goal named; the answer is that it lands on
            # the BLOCK, so the valve is required rather than optional.
            #
            # DELIBERATELY ITS OWN BRANCH, not `parked` bolted into the
            # closed-state alternation below. Both branches produce the same
            # ALLOW, so folding them would be invisible in behaviour — and that
            # is exactly the argument FOR splitting them: this log line is the
            # only durable record of WHY a worker turn-end was let go, and
            # "parked, coming back on its own" vs "closed, done" is the one
            # distinction the fleet sweeper and the user actually need
            # (constraint 2 of the goal). A merged branch would report every
            # parked Body as finished. Same fail-toward-protection property as
            # the closed valve: a missing or unreadable manifest matches
            # neither and falls through to the BLOCK.
            #
            # AN OPEN RE-POLL OWES A SELECT (, 2026-11-18).
            # park-due answering DUE opens a re-poll: repoll_opened_at later than
            # last_parked_at (parked_at before any re-park), the same predicate
            # parked-body-gate.py lets work through on. From then the Body owes
            # SELECT: a claim resumes it, no eligible goal parks it again. Measured:
            # one worker Body, parked 07:55Z 11-18 (fence-stall), was told DUE by park-due and
            # "continue" by the reducer poll at seven wakes 09:26-14:02Z; each time
            # the model re-armed its wakeup and ended the turn, this valve ALLOWed
            # it, and the Body worked on nothing for five hours (fleet-wide, 19 of
            # 47 DUE answers since 11-14 ended the same way). So a turn-end with the
            # re-poll open is BLOCKed with a plain-words rail that names no skill
            # (Zak-Code delivers a named skill's whole body), at most twice per
            # re-poll, and ALLOWed as before after that. ITS OWN GATE NAME keeps it
            # out of the worker fence's count (" BLOCK gate=worker-net "): that count
            # still holds the BLOCKs that parked this Body, so counting these would
            # re-park it at the first one and close the re-poll before any SELECT.
            # A missing, unreadable or malformed stamp, or a budget record that
            # cannot be written, falls through to today's ALLOW.
            # RAIL v2 (same trial, 11-18): the two trial Bodies answered v1's abstract
            # steps with rule reads and with vetting the walk's rows, and one re-armed
            # after a walk. Every walk on the fleet in 24 h read 0 eligible and 10
            # undetermined rows (most goals name no skill); 21 of 91 walk results led
            # first to a claim, 22 to a re-armed wakeup. So v2 names the poll and
            # worker_execute.py claim-top (one walk, the claim, the resume of a parked
            # Body; HELD, not a new claim, when the held-claim check finds one) and says
            # an undetermined row is claimable, as worker-loop Phase 1 does.
            _PK_BM="$HOOK_AGENT_DIR/sessions/$HOOK_SID/body-manifest.yaml"
            _PK_TS='[0-9][0-9][0-9][0-9]-[0-1][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]'
            _PK_OPEN="$(sed -n "s/^repoll_opened_at: '\{0,1\}\($_PK_TS\)'\{0,1\}[[:space:]]*\$/\1/p" "$_PK_BM" 2>/dev/null | head -n 1)"
            _PK_LAST="$(sed -n "s/^last_parked_at: '\{0,1\}\($_PK_TS\)'\{0,1\}[[:space:]]*\$/\1/p" "$_PK_BM" 2>/dev/null | head -n 1)"
            [ -n "$_PK_LAST" ] || _PK_LAST="$(sed -n "s/^parked_at: '\{0,1\}\($_PK_TS\)'\{0,1\}[[:space:]]*\$/\1/p" "$_PK_BM" 2>/dev/null | head -n 1)"
            # ROLLED OUT 11-18 (no trial gate): on four trial Bodies, 0 of 5 re-polls under v2 ended
            # on a re-armed wakeup (3 of 16 before, 2.53 h idle); at most one BLOCK per re-poll.
            if [ -n "$_PK_OPEN" ] && [ -n "$_PK_LAST" ] && [[ "$_PK_OPEN" > "$_PK_LAST" ]]; then
                _PK_STATE="$HOOK_AGENT_DIR/sessions/$HOOK_SID/repoll-open-blocks"
                _PK_N=0
                if [ -e "$_PK_STATE" ]; then
                    _PK_PREV="$(sed -n '1p' "$_PK_STATE" 2>/dev/null)"
                    if [ "${_PK_PREV% *}" = "$_PK_OPEN" ]; then
                        _PK_N="${_PK_PREV##* }"
                        case "$_PK_N" in ''|*[!0-9]*) _PK_N=2 ;; esac
                    fi
                fi
                if [ "$_PK_N" -lt 2 ] && { printf '%s %s\n' "$_PK_OPEN" "$((_PK_N + 1))" > "$_PK_STATE.tmp.$$" \
                        && mv -f "$_PK_STATE.tmp.$$" "$_PK_STATE"; } 2>/dev/null; then
                    echo "$(date +%Y-%m-%dT%H:%M:%S) BLOCK gate=worker-net-repoll-open sid=$HOOK_SID agent=$HOOK_AGENT n=$((_PK_N + 1)) opened=$_PK_OPEN" >> "$LOG" 2>/dev/null || true
                    printf '{"decision": "block", "reason": "%s"}\n' "Parked worker Body with its re-poll OPEN: park-due answered DUE at $_PK_OPEN, and since then this Body has neither claimed a goal nor parked again, so the turn does not end yet. Re-arming a wakeup does not take the re-poll. Finish the DUE path of worker-loop Phase -0: the preamble, then the Phase 0.5 poll, py -3 core/scripts/worker_reducer_liveness.py. On rc 1, park again. On rc 0, run py -3 core/scripts/worker_execute.py claim-top --top 10: it walks the queue once, claims the first row this Body may take, and resumes this Body. Its rows read undetermined because most goals name no skill; an undetermined row is claimable, and you judge it after the claim, from the record claim-top prints. CLAIMED or HELD: work that goal. NO-CLAIM: park again. Any of these lets the turn end."
                    unset _PK_BM _PK_TS _PK_OPEN _PK_LAST _PK_STATE _PK_N _PK_PREV
                    exit 0
                fi
                rm -f "$_PK_STATE.tmp.$$" 2>/dev/null || true
            fi
            unset _PK_BM _PK_TS _PK_OPEN _PK_LAST _PK_STATE _PK_N _PK_PREV
            echo "$(date +%Y-%m-%dT%H:%M:%S) ALLOW gate=worker-net-body-parked sid=$HOOK_SID agent=$HOOK_AGENT" >> "$LOG" 2>/dev/null || true
            # ARM THE PARK RE-POLL FROM HERE (, Zak-Code ADR-0102). The
            # park turn is supposed to end on the Body's own
            # ScheduleWakeup(<park-resume prompt>, 3600, noop=false, reason="park re-poll") — and measured across 26
            # sessions on 2026-08-29 the model armed a wake-up ONCE, so a
            # parked Body sat at its prompt exactly like a closed one. This hook
            # is the one process that positively knows the Body is parked, at
            # the last moment before the prompt, so it arms the re-poll itself:
            # a Zak-Code harness honours the `wakeup` key (replace-slot, clamped
            # to 3600s, persisted on the session); Claude Code ignores unknown
            # keys, so the line is harmless there and the Body's own arm stands.
            # Emitted INSTEAD of falling through to the gates below, which would
            # ALLOW anyway for a worker SID and could never be reached with a
            # second JSON document on stdout without turning this into a
            # fail-open parse. The prompt is a natural-language line, never a
            # slash command (schedule-wakeup-correctness.md). SELECT is
            # conditional on the poll (): "poll and SELECT" read as
            # unconditional, and a reviewer flagged a correct rc-1 re-park.
            printf '%s\n' '{"wakeup": {"prompt": "Parked worker Body: re-enter /worker-loop at Phase -0 (the manifest reads parked = RESUMABLE) and re-run the Phase 0.5 reducer poll. SELECT only on rc 0 (a claim resumes this Body, no eligible goal re-parks it); rc 1 re-parks it without SELECT.", "delay_seconds": 3600}}'
            exit 0
        elif grep -Eq "^body_state: '?(closed-pending-merge|merged|closed-stale|closed-graceful)'?[[:space:]]*$" \
                "$HOOK_AGENT_DIR/sessions/$HOOK_SID/body-manifest.yaml" 2>/dev/null; then
            # 4th safety valve (2026-08-09, 04:39->04:49): a GENUINELY-
            # CLOSED Body's later turn-ends must stand the net down. After a
            # genuine close the branch above CONSUMED the body-closing sentinel
            # and the fork WM SURVIVES the close by design, so this elif's own
            # discriminators read exactly like a between-units text-death —
            # while the DURABLE closure record, body-manifest.yaml body_state,
            # says closed. The deadman wakeup armed by the last work unit still
            # fires ~600s post-close, so this shape occurs after EVERY genuine
            # worker close; without this valve that firing was BLOCKed into a
            # pointless second sentinel ceremony (close-body-on-genuine returns
            # 'not-active'). Matched quoted or unquoted; a missing or
            # unreadable manifest falls through to the BLOCK, so the net fails
            # toward protection and only a positively-read closed state stands
            # it down.
            echo "$(date +%Y-%m-%dT%H:%M:%S) ALLOW gate=worker-net-body-closed sid=$HOOK_SID agent=$HOOK_AGENT" >> "$LOG" 2>/dev/null || true
            # A CLOSED Body needs no net: drop whatever wake-up the last work unit
            # armed so it does not fire a resurrection prompt into a finished
            # session (Zak-Code ADR-0102 `cancel`; Claude Code ignores the key,
            # where the resurrection prompt's own closed-set read is the guard).
            printf '%s\n' '{"wakeup": {"cancel": true}}'
            exit 0
        elif MIND_AGENT="$HOOK_AGENT" bash \
                "$CORE_ROOT/scripts/background-jobs.sh" \
                has-pending --body-sid "$HOOK_SID" --types external-wait-sleep >/dev/null 2>&1 \
             && MIND_AGENT="$HOOK_AGENT" $PY "$CORE_ROOT/scripts/loop_exhaustion_fence.py" \
                --claim-held --sid "$HOOK_SID" >/dev/null 2>>"$LOG"; then
            # AWAITING-RUNNER valve (). A worker that holds a claim and
            # has yielded behind a REGISTERED wait (`EXTERNAL_WAIT=1
            # interruptible-sleep.sh`, run_in_background) is waiting on a tracked
            # runner, not text-dead: the harness re-invokes it when the wait exits.
            # The reducer has this valve in its background-jobs gate (below), but
            # this branch exits first, so a worker mid-unit behind a run longer
            # than the 600 s Bash cap could answer each turn-end only with another
            # tool call -- it busy-spun. Same has-pending check as the reducer's,
            # run here before the BLOCK.
            #
            # THE COMMAND IS SPLIT ACROSS LINES ON PURPOSE: the call-site pins on
            # the reducer gate (test_background_jobs_has_pending_types.py,
            # test_stop_hook_gate_integration.py, test_turn_end_gate_body_filter.py)
            # scan for THE line holding both `background-jobs.sh` and
            # `has-pending`, and this is a second, deliberate call site that must
            # not be mistaken for it (nor for its mutation targets).
            #
            # TWO CONDITIONS, BOTH REQUIRED, each fail-closed -- an unreadable
            # answer falls through to the BLOCK below, which is today's behaviour:
            #   1. a LIVE `external-wait-sleep` job owned by THIS sid. has-pending
            #      filters on owner_sid == --body-sid, the type, a live pid and a
            #      monitor goal or completion check, so a bare sleep (registers
            #      nothing) and another Body's job do not count; only this type is
            #      read, as at the reducer gate (guard-7474).
            #   2. a non-terminal claim held by THIS sid (`--claim-held`: False
            #      and an unreadable store both exit 1). A claimless Body sleeping
            #      is the idle spin the worker fence counts, so it stays BLOCKed.
            # No fence call here: the worker fence holds for a claim-holder and
            # counts only `BLOCK gate=worker-net` lines. MIND_AGENT is passed
            # inline because it is not exported until Gate 0 (guard-1742). A text
            # death with nothing registered still lands on the BLOCK below.
            echo "$(date +%Y-%m-%dT%H:%M:%S) ALLOW gate=worker-net-awaiting-runner sid=$HOOK_SID agent=$HOOK_AGENT" >> "$LOG" 2>/dev/null || true
            exit 0
        else
            # THE REPLY'S SHAPE: a continue rail, or the whole skill ().
            # The skill reason below names Skill('worker-loop'), and Zak-Code
            # answers a reason that names a skill by delivering that skill's WHOLE
            # body as the re-entry message (its ADR-0187/0190): 63,590 chars, ~16k
            # tokens, and the model starts the pass over at Phase -0, mid-unit. It
            # drops an ended skill body only when the whole TURN ends (its
            # ADR-0045), and one worker turn spans many of these BLOCKs, so each
            # one leaves another copy in context and brings the next compaction
            # closer. Measured 2026-10-28 on the 11 zc Bodies: 66 restarts in
            # 06:50-09:54Z, nearly every one after a text-only reply, and zero
            # completions in those 3 h. So on Zak-Code, whose Stop input carries
            # `iterations` (Claude Code's has none), a normal text-only end gets a
            # rail in plain words that names no skill call, and no body comes
            # with it. It falls back to the skill reason when the rail did not
            # take (this sid's last BLOCK was at most ONE model call ago: the reply
            # to the rail was text again), when the stop reason is neither a plain
            # `completed` nor a repeat guard's (the repeat rail, below), or when the
            # state file is unreadable. That bound is
            # what stops a model that cannot go on from being fed rails forever;
            # the skill reason is the old behaviour, with Zak-Code's own
            # veto_stall fence behind it.
            _WN_RAIL="skill"
            _WN_IN=""
            _WN_DELTA=""
            if [ -n "$PY" ]; then
                _WN_IN="$(printf '%s' "$STDIN_JSON" | $PY -c "import sys,json
d = json.load(sys.stdin)
i = d.get('iterations')
print(i if type(i) is int and i >= 0 else '-', d.get('stop_reason') or '-')" 2>/dev/null || true)"
            fi
            _WN_ITER="${_WN_IN%% *}"
            _WN_STOP="${_WN_IN#* }"
            case "$_WN_ITER" in ''|*[!0-9]*) _WN_ITER="" ;; esac
            if [ -n "$_WN_ITER" ]; then
                _WN_STATE="$HOOK_AGENT_DIR/sessions/$HOOK_SID/worker-net-last-block"
                _WN_PREV=""
                _WN_PREV_RAIL=""
                if [ -e "$_WN_STATE" ]; then
                    _WN_PREV="$(sed -n 's/^iterations=\([0-9][0-9]*\)$/\1/p' "$_WN_STATE" 2>/dev/null | head -n 1)"
                    [ -n "$_WN_PREV" ] || _WN_PREV="unreadable"
                    _WN_PREV_RAIL="$(sed -n 's/^rail=\([a-z][a-z]*\)$/\1/p' "$_WN_STATE" 2>/dev/null | head -n 1)"
                fi
                #  step 0: the model calls since the previous BLOCK, for the row below.
                case "$_WN_PREV" in
                    ''|unreadable) ;;
                    *) _WN_DELTA=$((_WN_ITER - _WN_PREV)) ;;
                esac
                # THE REPEAT RAIL: a turn Zak-Code's repeat guards ended (doom_loop, stuck) was a
                # model making calls, not one with nothing left to do, so it gets a short rail
                # worded for a repeat. Measured 2026-11-27 00:00-10:45Z on the 11 worker Bodies:
                # 19 BLOCKs delivered the skill (537 KB), 13 of them right after a tool call rather
                # than a text reply, and on one Body 7 of 11 came within 5 min of the one before.
                # Its bound is not the one-call test: a guard needs 3 or more calls to fire, so that
                # test never trips. A guard stop within 10 calls of a repeat rail (the `rail=repeat`
                # mark below) means the rail did not take, and gets the skill, which Zak-Code's
                # veto_stall fence bounds; a Body holding a claim is never fenced on this side.
                case "$_WN_STOP" in
                    completed) _WN_TAKE="continue" ;;
                    doom_loop|stuck) _WN_TAKE="repeat" ;;
                    *) _WN_TAKE="" ;;
                esac
                if [ -n "$_WN_TAKE" ]; then
                    case "$_WN_PREV" in
                        unreadable) ;;
                        '') _WN_RAIL="$_WN_TAKE" ;;
                        *) if [ "$_WN_ITER" -lt "$_WN_PREV" ]; then
                               _WN_RAIL="$_WN_TAKE"
                           elif [ "$_WN_TAKE" = "repeat" ] && [ "$_WN_PREV_RAIL" = "repeat" ] \
                                   && [ "$_WN_DELTA" -le 10 ]; then
                               :   # the repeat rail did not take: the skill
                           elif [ $((_WN_ITER - _WN_PREV)) -gt 1 ]; then
                               _WN_RAIL="$_WN_TAKE"
                           fi ;;
                    esac
                fi
                unset _WN_TAKE _WN_PREV_RAIL
                if ! { printf 'iterations=%s\n' "$_WN_ITER" > "$_WN_STATE.tmp.$$" \
                        && { [ "$_WN_RAIL" != "repeat" ] || printf 'rail=repeat\n' >> "$_WN_STATE.tmp.$$"; } \
                        && mv -f "$_WN_STATE.tmp.$$" "$_WN_STATE"; } 2>/dev/null; then
                    # Unrecorded, the NEXT BLOCK could not tell a rail that did
                    # not take, so it could never escalate: give the skill now.
                    rm -f "$_WN_STATE.tmp.$$" 2>/dev/null || true
                    _WN_RAIL="skill"
                fi
                unset _WN_STATE _WN_PREV
            fi
            echo "$(date +%Y-%m-%dT%H:%M:%S) BLOCK gate=worker-net sid=$HOOK_SID agent=$HOOK_AGENT rail=$_WN_RAIL stop=${_WN_STOP:--} delta=${_WN_DELTA:--}" >> "$LOG" 2>/dev/null || true
            unset _BODY_WM _CLOSE_SENTINEL _WN_DELTA
            # Worker loop-exhaustion fence (). Called AFTER the append
            # above so the streak counts the turn-end being decided, the order
            # both reducer call sites keep. FENCE_ROLE=worker writes NO stop
            # signal: its decisive rung PARKS this Body and alerts, and the park
            # changes only the NEXT turn-end, through the park valve above -- this
            # one stays a BLOCK. stderr goes to the log, never /dev/null: the
            # recorder's notify verdict rides on it (guard-3737). Fail-open: empty
            # on any error; reason-only, like the sensor line below.
            _WN_FENCE=""
            if [ -n "$HOOK_AGENT" ]; then
                _WN_FENCE="$(MIND_AGENT="$HOOK_AGENT" HOOK_SID="$HOOK_SID" HOOK_LOG="$LOG" FENCE_ROLE=worker \
                    bash "$CORE_ROOT/scripts/loop-exhaustion-fence.sh" 2>>"$LOG" || true)"
                _WN_FENCE="$(printf '%s' "$_WN_FENCE" | tr -d '\000-\037' | sed 's/\\/\\\\/g; s/"/\\"/g' || true)"
            fi
            # Context sensor line (guard-6380, ): the SAME scoped call as
            # the reducer's CTX_MSG block below, which this branch exits before --
            # so a worker never saw the falsifier for a harness marker reading 0
            # (2026-09-25/26: ~145 worker-net BLOCKs answered with sleeps).
            # Fail-open: empty on any error; reason-only, never the decision.
            _WN_CTX=""
            if [ -n "$HOOK_AGENT" ]; then
                # MIND_SID lets the banner read THIS session's own copy when it has
                # one, instead of the agent-wide file's last-writer reading ().
                _WN_CTX="$(MIND_AGENT="$HOOK_AGENT" MIND_SID="$HOOK_SID" \
                    bash "$CORE_ROOT/scripts/context-budget-banner.sh" 2>/dev/null || true)"
                _WN_CTX="$(printf '%s' "$_WN_CTX" | tr -d '\000-\037' | sed 's/\\/\\\\/g; s/"/\\"/g' || true)"
            fi
            if [ "$_WN_RAIL" = "continue" ]; then
                _WN_REASON="Worker Body turn ended on a text reply instead of a tool call. That is not a stop, and it is not a reason to start the pass over: carry on from the exact step you were on, and make your next action a tool call that does the work; an echo is not a step. Mid-unit (you hold a claimed goal): take that unit's next step, or if it has none you can take, release the claim and begin the next pass. Unit just closed or released: begin the next pass by loading the worker-loop skill, never the reducer's aspirations loop. Do NOT write a text summary first; this loop never gives a final answer."
            elif [ "$_WN_RAIL" = "repeat" ]; then
                _WN_REASON="Worker Body turn was ended by the harness because your calls repeated without progress (stop: $_WN_STOP). That is not a stop, and it is not a reason to start the pass over. Do not make the repeated call again (if it was a read, its answer is already above): carry on from the step you were on with a different call that moves it forward; an echo is not a step. Mid-unit (you hold a claimed goal): if that unit has no next step you can take, release the claim and begin the next pass. Unit just closed or released: begin the next pass by loading the worker-loop skill, never the reducer's aspirations loop. Do NOT write a text summary first; this loop never gives a final answer."
            else
                _WN_REASON="Worker Body turn ended without a Skill(worker-loop) re-entry (a text summary or autocompact terminated the turn). Your FIRST action MUST be: Skill('worker-loop') — NOT Skill('aspirations'), which is the REDUCER-only re-entry (guard-517/guard-463). Do NOT emit a text summary first. No eligible goal is NOT a close: worker-loop Phase 1 PARKS this Body (resumable). The ONLY close is an EXPIRED park, which Phase 1 takes itself."
            fi
            printf '{"decision": "block", "reason": "%s%s%s"}\n' \
                "$_WN_REASON" \
                "${_WN_FENCE:+ $_WN_FENCE}" \
                "${_WN_CTX:+ $_WN_CTX}"
            unset _WN_CTX _WN_FENCE _WN_REASON _WN_RAIL _WN_IN _WN_ITER _WN_STOP
            exit 0
        fi
    fi
    unset _BODY_WM _CLOSE_SENTINEL
fi

# --- Gate 0-pre: reverse a FALSE recovery demotion BEFORE any not-the-runner exit
# (; completes  part 3) ---
# THE DEFECT THIS CLOSES. This reversal used to sit at Gate 1-pre, BELOW Gate 0. But
# recovery-gate.sh's demotion runs session-manifest-clear.sh, which rm -f's
# running-session-id — so the demoted session arrives here with NO runner file, Gate 0
# ALLOWs and `exit 0`s, and Gate 1-pre is never reached. The reversal was therefore
# UNREACHABLE IN PRODUCTION for the exact state it exists to repair.
# Measured twice, two boxes: zeta 2026-09-16 (demote 11:16:28 -> preconditions
# ok=true 11:19:29 -> `ALLOW gate=no-runner` 11:19:46); bravo sid a2ac1676,
# demoted 2026-08-07T08:27:03 with cause "heartbeat=FRESH" — the false-demotion-of-a-
# live-loop case this reversal exists for — then EIGHT `gate=no-runner` exits across
# 4h50m and a ninth three days later. `grep -c YANK-REVERSED` = 0 over a log carrying
# seven OTHER ALLOW gate kinds with real counts, so the zero is a real zero.
#
# WHY HERE, NOT INSIDE GATE 0 (guard-1536: fix the INSTRUCTION, not the one observed
# path). Gate 0 is the exit we measured, not the invariant. The invariant is that
# EVERY gate below concludes "not the runner" or "not running" from state the
# demotion itself destroyed: Gate 0 reads the deleted runner file, Gate 0's mismatch
# arm and Gate 0b read the wiped RUNNER_SID, Gate 1 reads the yanked agent-state.
# Special-casing Gate 0 would rebuild the identical trap one gate down.
#
# THIS IS rb-662(1) IN BASH — the same remedy the per-Body branch above applies, for
# the same reason: a SINGLE-SIGNAL trigger (a recovery-log row naming THIS sid) was
# wired inside an AGGREGATE gate (runner-file-present AND state-IDLE), which silently
# drops the single-signal-only path. Hoist above the aggregate gate, keep a
# signal-level guard. Claim-once is already owned by recovery_yank.py preconditions
# ("not already reversed"), so a re-fire is a no-op.
#
# COST. The signal-level guard is the recovery-log file test, so a box that has never
# been demoted pays ONE bash file test and spawns nothing. session-state-get.sh is
# called INSIDE the guard deliberately — hoisting it unguarded would put a subprocess
# on the hot path that `gate=no-runner` takes 18 times on this box alone.
#
# NEWLY REACHABLE (guard-3699). This change is what ARMS recovery-yank-reverse.sh in
# production for the first time — its success path has never executed anywhere
# (YANK-REVERSED = 0 fleet-wide), so the restore below is live but unexercised. Every
# precondition is re-derived inside recovery_yank.py (this sid IS the demoted runner,
# bound autonomous before the yank, inside the window, no user-stop artifact after it,
# no peer holding the claim) and any miss returns rc=1 having written nothing, so an
# observer session, a worker Body, or a foreign sid that now reaches this line is a
# no-op rather than a restore.
#
# MIND_AGENT is NOT exported yet at this point (that happens below, before Gate 1),
# so both state reads carry an explicit env-assignment prefix. A literal
# `VAR=value bash ...` prefix is valid; the file-header warning is about using a
# VARIABLE as the prefix (`$_A bash ...`), which bash does not treat as one.
if [ -f "$HOOK_AGENT_DIR/session/recovery-log.jsonl" ] \
   && [ -f "$CORE_ROOT/scripts/recovery-yank-reverse.sh" ]; then
    _RY_STATE=$(MIND_AGENT="$HOOK_AGENT" bash "$CORE_ROOT/scripts/session-state-get.sh" 2>/dev/null || echo "UNINITIALIZED")
    if [ "$_RY_STATE" = "IDLE" ] \
       && bash "$CORE_ROOT/scripts/recovery-yank-reverse.sh" --agent "$HOOK_AGENT" --sid "$HOOK_SID" >>"$LOG" 2>&1; then
        # The restore re-wrote running-session-id. RUNNER_SID was read above from
        # the file the demotion had already deleted, so re-read it here or every gate
        # below judges the RESTORED runner on wiped state.
        RUNNER_SID=""
        [ -f "$RUNNER_FILE" ] && RUNNER_SID=$(cat "$RUNNER_FILE" 2>/dev/null | tr -d '\r\n' || echo "")
        _RY_STATE=$(MIND_AGENT="$HOOK_AGENT" bash "$CORE_ROOT/scripts/session-state-get.sh" 2>/dev/null || echo "UNINITIALIZED")
        echo "$(date +%Y-%m-%dT%H:%M:%S) YANK-REVERSED sid=$HOOK_SID agent=$HOOK_AGENT state=$_RY_STATE" >> "$LOG" 2>/dev/null || true
    fi
    unset _RY_STATE
fi

# --- Gate 0-stop: an UNFINISHED graceful stop holds its own session's turn open
# () ---
# THE DEFECT. Graceful-stop D1 sets IDLE long before D7 finishes the stop, and Gate 1
# below ALLOWs every non-RUNNING turn-end (its own comment names it the allow-path a
# graceful stop takes), so nothing held the turn open between D1 and D7. Measured
# 2026-09-24 on a DEV vessel: the mind ended its turn mid-D4 -- the wake-up gate's IDLE
# refusal had told it "this turn ends normally" -- and Step 9's handoff and D4.5-D7
# never ran.
#
# WHY HERE, ABOVE GATE 0. The stopping session must be held both before D6 (runner file
# present and SID matching, where Gate 1 would ALLOW) and after it (D6 deletes
# running-session-id, where Gate 0 would ALLOW gate=no-runner). Only a gate above both
# reaches the two windows. It sits below Gate 0-pre so a reversed false demotion reads
# RUNNING and is never held here.
#
# THE PREDICATE is stop_in_progress.py's, shared with schedule-wakeup-gate.py (whose
# IDLE refusal now names the same continuation): not RUNNING + stop-target-mode present
# + stop-requested consumed (D3) + agent-mode still autonomous + THIS sid is the runner's
# (running-session-id, else latest-session-id once D6 has run). Only the runner writes
# those two files, so observers and worker Bodies are never held.
#
# BOUNDED (rb-11273): a veto checked ahead of every other gate needs its own bound,
# because none behind it can fire. At most stop_in_progress.MAX_BLOCKS BLOCKs per stop,
# counted in this log since stop-target-mode was written. After that the turn-end falls
# through to the gates below, which ALLOW exactly as before, and a STOP-UNFINISHED-CAP
# line records that the stop was left unfinished -- a stop that cannot complete never
# wedges a turn.
#
# COST: two bash file tests when no stop is pending. $PY runs only while stop-target-mode
# exists AND stop-requested is already consumed, i.e. inside D3..D7. FAIL-OPEN: a fault
# prints `pass error:...` or nothing, and every gate below runs unchanged.
if [ -f "$HOOK_AGENT_DIR/session/stop-target-mode" ] \
   && [ ! -f "$HOOK_AGENT_DIR/session/stop-requested" ] && [ -n "$PY" ]; then
    _SU_OUT=$($PY "$CORE_ROOT/scripts/stop_in_progress.py" --session-dir "$HOOK_AGENT_DIR/session" \
        --sid "$HOOK_SID" --log "$LOG" 2>/dev/null || echo "")
    _SU_VERDICT="${_SU_OUT%%$'\n'*}"
    _SU_PAYLOAD=""
    case "$_SU_OUT" in *$'\n'*) _SU_PAYLOAD="${_SU_OUT#*$'\n'}" ;; esac
    case "$_SU_VERDICT" in
        "block "*)
            if [ "${_SU_PAYLOAD:0:1}" = "{" ]; then
                echo "$(date +%Y-%m-%dT%H:%M:%S) BLOCK gate=stop-unfinished sid=$HOOK_SID agent=$HOOK_AGENT ${_SU_VERDICT#block }" >> "$LOG" 2>/dev/null || true
                printf '%s\n' "$_SU_PAYLOAD"
                exit 0
            fi
            ;;
        "cap "*)
            echo "$(date +%Y-%m-%dT%H:%M:%S) STOP-UNFINISHED-CAP sid=$HOOK_SID agent=$HOOK_AGENT ${_SU_VERDICT#cap } -- turn-end allowed below; the graceful stop is left unfinished" >> "$LOG" 2>/dev/null || true
            ;;
    esac
    unset _SU_OUT _SU_VERDICT _SU_PAYLOAD
fi

# --- Gate 0-start: hold a BOUND /start whose turn ended before its join () ---
# THE GAP. The start-unbound hold (, on the no-agent branch above) covers a
# /start whose turn ends BEFORE the binding write. The next window was open: the binding
# is written, so the agent resolves, but the turn ends before start-join-worker.sh forks
# the per-Body WM and writes the manifest. A cross-box worker has no running-session-id
# by design, so Gate 0 below ALLOWs gate=no-runner and nothing holds the session again.
# Replayed over the zc fleet's hook logs 2026-10-30..11-06: 32 sessions logged that ALLOW
# before they ever reached the worker branch. On the 6 whose manifests survive, the join
# came 7 to 15 min after it (5) and 4 h 28 min after it (1).
#
# WHY HERE. Below Gate 0-pre and Gate 0-stop, so a demoted runner's yank reversal and an
# unfinished graceful stop are never pre-empted; above both of Gate 0's not-the-runner
# exits (no runner file, or another SID's), the union the per-Body branch keys on.
#
# THE PREDICATE, cheapest test first, so a Claude Code turn-end pays file tests and a
# case and spawns nothing: not the runner; no fork WM and no manifest for THIS sid (a
# joined Body took the per-Body branch above); the Stop input carries `iterations`
# (Claude Code's has none); the binding says mode autonomous (an observer binds reader or
# assistant, and a legacy .active-agent binding has no binding.yaml: neither is held);
# and start_unbound_hold.py names THIS agent as the target of the session's newest slash
# command, a /start within the hour. Held at most twice per session, counted from this
# log, so a /start that refused or HALTed on purpose is released at the third turn-end.
# The reason names no skill call (see start-unbound). FAIL-OPEN: any miss falls through
# to Gate 0 unchanged.
#
# THE SELF-NAMED RUNNER FILE (). /start's runner triple-write runs BEFORE its
# acquire and names THIS sid, and only start-join-worker.sh's CW-pre deletes it on a
# join-as-worker verdict, so a turn that ended in between read as the runner here and fell
# to Gate 1's not-running ALLOW (a fleet box, 2026-11-07 07:11:48). Such a session is held too
# unless agent-state reads RUNNING, which a real reducer sets right after its proceed
# verdict; that one state read runs only after every cheaper test above it has passed.
_SB_SELF=""
[ -n "$RUNNER_SID" ] && [ "$RUNNER_SID" = "$HOOK_SID" ] && _SB_SELF=1
if { [ ! -f "$RUNNER_FILE" ] || { [ -n "$RUNNER_SID" ] && [ "$HOOK_SID" != "$RUNNER_SID" ]; } || [ -n "$_SB_SELF" ]; } \
   && [ -n "$PY" ] \
   && [ ! -f "$HOOK_AGENT_DIR/sessions/$HOOK_SID/working-memory.yaml" ] \
   && [ ! -f "$HOOK_AGENT_DIR/sessions/$HOOK_SID/body-manifest.yaml" ]; then
    case "$STDIN_JSON" in
        *'"iterations"'*)
            if grep -Eq "^mode: '?autonomous'?[[:space:]]*$" "$HOOK_AGENT_DIR/sessions/$HOOK_SID/binding.yaml" 2>/dev/null; then
                _SB_HELD=""
                if [ -z "$_SB_SELF" ] || [ "$(MIND_AGENT="$HOOK_AGENT" bash "$CORE_ROOT/scripts/session-state-get.sh" 2>/dev/null || true)" != "RUNNING" ]; then
                    _SB_HELD="$(printf '%s' "$STDIN_JSON" | $PY "$CORE_ROOT/scripts/start_unbound_hold.py" 2>>"$LOG" || true)"
                fi
                if [ "$_SB_HELD" = "hold $HOOK_AGENT" ]; then
                    _SB_N=$(grep -cF "BLOCK gate=start-bound sid=$HOOK_SID " "$LOG" 2>/dev/null || true)
                    case "$_SB_N" in ''|*[!0-9]*) _SB_N=0 ;; esac
                    if [ "$_SB_N" -lt 2 ]; then
                        _SB_N=$((_SB_N + 1))
                        echo "$(date +%Y-%m-%dT%H:%M:%S) BLOCK gate=start-bound sid=$HOOK_SID agent=$HOOK_AGENT hold=$_SB_N" >> "$LOG" 2>/dev/null || true
                        printf '{"decision": "block", "reason": "%s"}\n' \
                            "START NOT FINISHED (g-375-253): this session ran /start $HOOK_AGENT and is bound (mode autonomous), but it is not a RUNNING reducer and has not joined as a worker: its session dir under agents/$HOOK_AGENT/sessions/ has no working-memory.yaml and no body-manifest.yaml. Nothing holds such a session after this, so a worker Body stops here for good. If /start displayed a refusal or a HALT, that stop is deliberate: end the turn again. Otherwise continue /start from the step it stopped at, with tool calls, not a text reply. On a worker Body the whole worker branch is ONE Bash call with a 600000 ms timeout: bash core/scripts/start-join-worker.sh --agent $HOOK_AGENT; echo JOIN_RC=\$? and then, after JOIN_RC=0, load the worker-loop skill. Hold $_SB_N of 2."
                        unset _SB_HELD _SB_N
                        exit 0
                    fi
                fi
            fi ;;
    esac
    unset _SB_HELD _SB_N
fi
unset _SB_SELF

# --- A stopped game-character Mind drops the wake-up still held on its session () ---
# Called on the three ALLOW exits below that mean "this Mind is stopped" (no-runner, not-running,
# stop-loop). Prints one wakeup cancel when profile.yaml selects game-character, and one for a Mind
# that runs v2, whose wake-up resolves to Skill('v2-run') in the same way, and nothing for a
# fleet Mind, as those exits always did. The sentinel armed with every BLOCK (the payload at the end of
# this hook) stays held on the served harness (Zak-Code ADR-0102) until it fires, and after the stop
# it resolves to Skill('character-loop'): this cancel removes that cause where the hook knows the
# Mind is stopped, and character-next.sh's idle row refuses the entry if a wake-up fires anyway.
# Claude Code ignores the key. ONE JSON document on stdout, never two (rb-9726).
# Rationale (WHY the loop reads agent-state and the hook cancels): core/config/rationale/character-loop.md
cancel_character_wakeup() {
    case "$(bash "$CORE_ROOT/scripts/loop-profile-get.sh" "$HOOK_AGENT_DIR" 2>/dev/null || echo fleet)" in
        game-character|v2) printf '%s\n' '{"wakeup": {"cancel": true}}' ;;
    esac
    return 0
}

# --- Gate 0: Session identity — only block the runner session ---
# Behaviour UNCHANGED; it simply now runs AFTER the per-Body branch above, so a
# worker on a no-runner box reaches its net / close producer first instead of
# exiting here. A GENUINE close still falls through to an ALLOW (the close path
# can never be trapped), and a box that never forked a Body arrives here having
# paid one extra bash file test and zero py-3 calls.
if [ ! -f "$RUNNER_FILE" ]; then
    echo "$(date +%Y-%m-%dT%H:%M:%S) ALLOW gate=no-runner sid=$HOOK_SID agent=$HOOK_AGENT" >> "$LOG" 2>/dev/null || true
    cancel_character_wakeup
    exit 0
fi
if [ -n "$RUNNER_SID" ] && [ "$HOOK_SID" != "$RUNNER_SID" ]; then
    echo "$(date +%Y-%m-%dT%H:%M:%S) ALLOW gate=sid-mismatch sid=$HOOK_SID runner=$RUNNER_SID agent=$HOOK_AGENT runner_token=$RUNNER_TOKEN_LOG" >> "$LOG" 2>/dev/null || true
    exit 0  # Different session — not the autonomous loop runner, allow stop
fi

# --- Gate 0b: same SID, DIFFERENT owning process () ---
# THE WEDGE THIS CLOSES. Gate 0 above ALLOWs a turn-end only on a SID MISMATCH.
#  taught runner-identity-check.sh to eject a duplicate instance that
# SHARES the runner's SID, using the owning-PROCESS identity ("<pid>:<starttime>"
# of the nearest `claude` ancestor) — the only signal that differs between two
# concurrent sessions. Nothing taught THIS hook the same thing, so for the
# ejected process HOOK_SID == RUNNER_SID and the block above never fires: the
# pid-based gate ejects it from the loop on every re-entry while the SID-based
# hook BLOCKs its every turn-end. It can neither iterate nor stop. Measured on
# zeta 2026-08-22 over 3 consecutive turns; it does not self-resolve.
#
# THE ALLOW IS EXACTLY AS BROAD AS THE EJECT, AND NO BROADER. runner-identity-check
# ejects when (SID matches) AND (a stamped runner-proc names a DIFFERENT process)
# AND (that process is still live). The last two are runner_proc_foreign_live —
# the same function, sourced, not a second copy, because the wedge IS a
# disagreement between two predicates and a copy re-arms it one level down.
#
# THE SID-MATCH TEST IS RE-STATED HERE, NOT INHERITED FROM FALLING THROUGH THE
# BLOCK ABOVE. That fall-through also carries the RUNNER_SID-EMPTY case, where
# runner-identity-check FAIL-OPENS (`[ -n "$RUNNER_SID" ] || exit 0`) and ejects
# NOBODY. An allowance there would have no matching eject — a licence for the
# REAL runner to end its turn quietly, which is the one direction this hook must
# never widen in (guard-4315).
#
# IT COMPOSES WITH THE CROSS-BOX WORKER BRANCH ABOVE RATHER THAN SHADOWING IT —
# checked as a truth table over (runner-file, RUNNER_SID, HOOK_SID), not by
# reading. That branch is TAKEN on file-absent and on SID-differs; this one is
# evaluated ONLY on file-present + SID-matches, which is the single row that
# branch documents as deliberately NOT taken ("the REDUCER"). Zero overlap. What
# changes is that the row's "SID matches => this IS the reducer" assumption is
# the very one  falsified; Gate 0b handles the falsified subset and
# leaves the worker-net's re-entry contract untouched.
#
# FAIL-CLOSED TOWARD THE STATUS QUO: an unresolvable identity, an absent stamp, a
# dead stamped owner, or a stamp naming THIS process all return 1, leaving every
# pre-existing turn-end decision untouched. The allowance is added ONLY on
# positive evidence that some OTHER live process holds the role.
#
# COST, measured here (Linux 6.8, 10 reps): ~2ms/call on a box that has never
# stamped (one failed open, no /proc walk), ~12ms when the walk runs — against a
# hook whose latency budget is measured in seconds.
if [ -n "$RUNNER_SID" ] && [ "$HOOK_SID" = "$RUNNER_SID" ] && runner_proc_foreign_live "$HOOK_AGENT"; then
    echo "$(date +%Y-%m-%dT%H:%M:%S) ALLOW gate=same-sid-not-owner sid=$HOOK_SID runner=$RUNNER_SID agent=$HOOK_AGENT runner_token=$RUNNER_TOKEN_LOG" >> "$LOG" 2>/dev/null || true
    exit 0  # Duplicate instance ejected by runner-identity-check — let it stop
fi

# DO NOT use "$_A bash ..." — variable expansion is not recognized as an env
# assignment prefix by bash. Use export so all child processes inherit the agent.
export MIND_AGENT="$HOOK_AGENT"

# --- Gate 1: Not RUNNING → allow stop ---
STATE=$(bash "$CORE_ROOT/scripts/session-state-get.sh" 2>/dev/null || echo "UNINITIALIZED")
# Gate 1-pre ( part 3): a live reducer whose agent-state was YANKED to
# IDLE by recovery-gate.sh dies SILENTLY here — this gate ALLOWs any non-RUNNING
# turn-end, and nothing distinguishes "the user stopped me" from "a false crash
# recovery demoted me while I was alive". The process executing THIS hook is,
# by construction, alive. recovery-yank-reverse.sh re-derives the yank against
# that fact under narrow preconditions (this SID is the demoted runner, bound
# autonomous, the demotion is recent, no user-stop artifact post-dates it) and
# restores RUNNING; every other input returns non-zero and the status quo
# stands. The script is the whole mechanism — the hook only re-reads state.
# MOVED UP to Gate 0-pre (). It ran HERE, below Gate 0, which made it
# unreachable for the only state it repairs: the demotion deletes running-session-id,
# so Gate 0 ALLOWed and exited first. There is deliberately ONE call site now — the
# guards were identical apart from the STATE test, so the hoisted block covers exactly
# the same set and a second call here would only re-probe preconditions that
# recovery_yank.py has already marked reversed. STATE is read fresh below, so a
# successful reversal is picked up by Gate 1 without any further work here.
if [ "$STATE" != "RUNNING" ]; then
    # SG-c (-c): the runner session is ending. A graceful /stop sets
    # IDLE at D1 BEFORE stop-loop at D2, so THIS not-RUNNING gate — not Gate 2 —
    # is the allow-path that actually fires on a graceful stop (and it also
    # covers a crash/recovery-to-IDLE end). Before allowing the stop, roll any
    # unresolved deploy obligations into handoff.yaml so they are SURFACED in the
    # next session's boot summary instead of silently crossing the stop boundary.
    # Roll-then-ALLOW backstop: NEVER blocks the stop (an un-clearable framework-CI
    # obligation must not wedge a session), idempotent (dedup by repo+sha), and
    # fail-open. pending-deploys.yaml is NOT cleared — it lives in the agent-wide
    # session dir and persists for the next session's SG-b all-sweep (the source
    # of truth); handoff carries the visibility mirror. Also covers an
    # autocompact-interrupted graceful-stop D-flow.
    if [ -n "$HOOK_AGENT" ] && [ -n "$PY" ]; then
        _PDROLL=$($PY "$CORE_ROOT/scripts/pending-deploys.py" --agent "$HOOK_AGENT" roll-handoff 2>/dev/null || echo '')
        [ -n "$_PDROLL" ] && echo "$(date +%Y-%m-%dT%H:%M:%S) pending-deploys-roll agent=$HOOK_AGENT sid=$HOOK_SID $_PDROLL" >> "$LOG" 2>/dev/null || true
    fi
    echo "$(date +%Y-%m-%dT%H:%M:%S) ALLOW gate=not-running sid=$HOOK_SID agent=$HOOK_AGENT state=$STATE runner_token=$RUNNER_TOKEN_LOG" >> "$LOG" 2>/dev/null || true
    cancel_character_wakeup
    exit 0
fi

# --- Gate 2: stop-loop signal (set by /stop) → allow stop + cleanup ---
if bash "$CORE_ROOT/scripts/session-signal-exists.sh" stop-loop 2>/dev/null; then
    bash "$CORE_ROOT/scripts/session-signal-clear.sh" stop-loop
    echo "$(date +%Y-%m-%dT%H:%M:%S) ALLOW gate=stop-loop sid=$HOOK_SID agent=$HOOK_AGENT runner_token=$RUNNER_TOKEN_LOG" >> "$LOG" 2>/dev/null || true
    cancel_character_wakeup
    exit 0
fi

# --- Gate 2.5: Pending background agents → allow stop ---
# --body-sid scopes the check to THIS body (). The store is agent-wide
# (session/ singular), so without it a sibling WORKER body's dispatched agent
# ALLOWs the REDUCER's turn-end and removes its text-death net. HOOK_SID (parsed
# from the hook payload above) is the authoritative body id here — MIND_SID is
# NOT set in the hook environment (it is injected only into Bash tool calls), so
# the flag must be passed explicitly rather than read from env.
if bash "$CORE_ROOT/scripts/pending-agents.sh" has-pending --body-sid "$HOOK_SID" 2>/dev/null; then
    echo "$(date +%Y-%m-%dT%H:%M:%S) ALLOW gate=pending-agents sid=$HOOK_SID agent=$HOOK_AGENT runner_token=$RUNNER_TOKEN_LOG" >> "$LOG" 2>/dev/null || true
    exit 0
fi

# --- Gate 2.6: Pending long-running background jobs → allow stop ---
# pending-agents.sh (Gate 2.5) tracks short-lived Claude sub-agents (~10-min).
# background-jobs.sh tracks long-running OS processes (hours: SSH tunnels,
# Processor runs, etc.). They are SEPARATE data stores with SEPARATE schemas;
# checking only one was the asymmetry that let stop-hook BLOCK during a live
# long-running job while recovery-gate's Condition 4 (Path A) checked the
# correct one. Mirror recovery-gate so both surfaces agree.
# Fail-open via 2>/dev/null + exit-1-fallthrough: any script error treated as
# "no pending jobs" (BLOCK proceeds) — never the wrong direction for liveness.
# --body-sid: same reasoning as Gate 2.5 above (). An older
# background-jobs.py that does not know the flag exits 2 on the unknown
# argument, which this fail-open shape reads as "no pending jobs" — so a
# partial deploy in either order lands on BLOCK-proceeds, never on a wrong ALLOW.
# --types external-wait-sleep (2026-09-25): an ALLOW here is only safe for a
# job whose exit RE-INVOKES the model — the registered external-wait sleep,
# launched run_in_background from the model's own turn. A detached processor
# row (live PID + monitor goal, owned by the runner's own sid) satisfied the
# old gate at every turn-end for ~8h on a reducer: the hook exited 0 with no
# payload and nothing ever woke the loop. Other types still register, list and
# suppress zombie recovery (recovery-gate's agent-wide call passes no --types);
# they just cannot buy a silent turn-end. Same partial-deploy safety as
# --body-sid: an older background-jobs.py exits 2 on the unknown flag.
if bash "$CORE_ROOT/scripts/background-jobs.sh" has-pending --body-sid "$HOOK_SID" --types external-wait-sleep 2>/dev/null; then
    # Consult the loop-exhaustion fence BEFORE exiting (). This ALLOW
    # exits 137 lines before the fence's other call site on the BLOCK path, so
    # until now a session pacing indefinitely on registered sleeps was never
    # evaluated at all: measured on a 10.5h stall, all 9 turn-ends took this
    # path and THE FENCE DID NOT RUN A SINGLE TIME.
    #
    # Only the `stop` rung can ACT from here, and this path exits without a
    # payload, so the `pause` rung's text cannot ride the exit either. A session
    # on this path is ALREADY pacing on a registered sleep, i.e. already doing
    # what the BLOCK-path pause text asks; what it lacks is the warning that the
    # stop rung is coming (measured: ten turn-ends, then a stop, nothing said).
    # FENCE_ALLOW_PATH=1 below makes the fence LEAVE that warning as a notice
    # file () for the PostToolUse stop-signal relay to hand to the
    # model at its next tool call. The relay is the carrier because no
    # prompt-time hook reaches an autonomous session
    # (core/config/rationale/loop-stall-notice-relay.md). `stop` writes
    # stop-target-mode + stop-requested, which Phase -1.4 picks up at the next
    # loop entry.
    #
    # Stdout is discarded and errors swallowed: the fence is fail-safe by
    # construction (every unreadable input HOLDS) and this branch's ALLOW
    # decision is unchanged either way -- exactly like the BLOCK-path call, this
    # is additive and can never flip the verdict. Stderr goes to the log, as the
    # worker-net call does (guard-3737), so a notice that failed to write is
    # visible there; the BLOCK-path call captures stdout and drops stderr.
    echo "$(date +%Y-%m-%dT%H:%M:%S) ALLOW gate=background-jobs sid=$HOOK_SID agent=$HOOK_AGENT runner_token=$RUNNER_TOKEN_LOG" >> "$LOG" 2>/dev/null || true
    # THE ORDER IS LOAD-BEARING: the fence runs AFTER the append above, never
    # before it. compute_streak counts the turn-ends already IN the log, so
    # calling it first excludes THIS turn-end and the ALLOW path reads N-1
    # where the BLOCK path reads N -- that one writes its line (~:690) and
    # calls the fence ~126 lines later, so it always counts the turn-end it is
    # deciding about. The first cut of this branch () had the call
    # above the echo and shipped exactly that off-by-one; it was caught by the
    # fresh-eyes pass on its own commit, not by the tests, because the test
    # written alongside it pinned the wrong order too.
    # Cost of the skew, measured on the session that introduced it: 27 of 40
    # turn-ends took THIS path at a median 536s apart, so one uncounted
    # turn-end is ~9 minutes of extra latency per rung -- on the very path the
    # branch exists to cover. Do not "tidy" this call back above the echo.
    if [ -n "$HOOK_AGENT" ]; then
        MIND_AGENT="$HOOK_AGENT" HOOK_SID="$HOOK_SID" HOOK_LOG="$LOG" FENCE_ALLOW_PATH=1 \
            bash "$CORE_ROOT/scripts/loop-exhaustion-fence.sh" >/dev/null 2>>"$LOG" || true
    fi
    exit 0
fi
_T_AFTER_GATES=$(date +%s%3N)

# --- BLOCK: Agent is RUNNING, no stop signal — keep the loop alive ---
# WHY this file: Autocompact changes the session ID. session-save-id.sh (the
# SessionStart hook) needs to know which agent just compacted so it can update
# running-session-id with the new SID. This file contains the OLD SID — if it
# matches running-session-id, session-save-id.sh knows this agent just compacted.
# Lives in the agent's session dir (not project root) to avoid multi-agent races.
echo "$HOOK_SID" > "$HOOK_AGENT_DIR/session/compact-pending"
echo "$(date +%Y-%m-%dT%H:%M:%S) BLOCK sid=$HOOK_SID agent=$HOOK_AGENT runner_token=$RUNNER_TOKEN_LOG" >> "$LOG" 2>/dev/null || true

# --- Trailing-text detection (Layer-C, ) — fail-open observability ---
# Run detector on the Stop-hook event to identify trailing-prose patterns that
# would have killed the loop if the hook had not fired (rb-629, guard-454).
# On severity=high, enrich BLOCK message with a marker diagnostic AND append
# a record to loop-death-detections.jsonl for post-hoc analysis. Detector
# errors must not break Stop hook (fail-open via 2>/dev/null + || true).
TTD_MARKER=""
TTD_SEVERITY=""
TTD_EVIDENCE=""
TTD_ENDS_WITH_TOOL=""
TTD_DETECTOR="$WORLD_DIR/scripts/trailing-text-detector.py"
if [ -f "$TTD_DETECTOR" ]; then
    # Hard timeout (, sq-011 forward-prediction). A hanging detector
    # (slow disk read on transcript_path, infinite loop on malformed JSONL,
    # network mount latency) would hang the Stop hook itself, so the agent's
    # Stop event never resolves and the loop dies a different way. SIGTERM at
    # 2s; SIGKILL 1s later if SIGTERM didn't take. timeout exit=124 → empty
    # TTD_RESULT → fail-open (no marker emitted, BLOCK still fires correctly).
    TTD_RESULT=$(printf '%s' "$STDIN_JSON" | timeout --kill-after=1 2 $PY "$TTD_DETECTOR" --stop-hook 2>/dev/null || true)
    if [ -n "$TTD_RESULT" ]; then
        TTD_MARKER=$(printf '%s' "$TTD_RESULT" | $PY -c "import sys,json;d=json.loads(sys.stdin.read() or '{}');print(d.get('marker') or '')" 2>/dev/null || echo "")
        TTD_SEVERITY=$(printf '%s' "$TTD_RESULT" | $PY -c "import sys,json;d=json.loads(sys.stdin.read() or '{}');print(d.get('severity') or '')" 2>/dev/null || echo "")
        TTD_EVIDENCE=$(printf '%s' "$TTD_RESULT" | $PY -c "import sys,json;d=json.loads(sys.stdin.read() or '{}');print(d.get('evidence') or '')" 2>/dev/null || echo "")
        # ends_with_tool is the detector's own AUTHORITATIVE compliance signal
        # (its loader comment says so): the last content block was a tool_use.
        # Lives under `context`, not at top level. Normalised to lowercase so
        # the shell test below is stable against Python's True/False casing.
        TTD_ENDS_WITH_TOOL=$(printf '%s' "$TTD_RESULT" | $PY -c "import sys,json;d=json.loads(sys.stdin.read() or '{}');print(str((d.get('context') or {}).get('ends_with_tool')).lower())" 2>/dev/null || echo "")
    fi
fi

# Append to detection log (fail-open). severity=high OR the canonical
# text-death shape: marker=trailing_prose with ends_with_tool=false.
#
# WHY trailing_prose is admitted despite being severity=low ().
# The severity ladder ranks how confidently the detector can name WHY a turn
# ended in prose; `trailing_prose` is its fallback branch, so the SHAPE the
# return protocol exists to catch is structurally capped at "low" and could
# never reach this append. That is not a cosmetic gap: the only consumer,
# stop-hook-analyze.sh, uses this ledger as a false-positive SUPPRESSION
# allow-list -- a BLOCK streak with zero records here is discarded as a
# sleep-cycle (). So a real trailing_prose text-death was suppressed
# as a false positive, which is the opposite of the intent.
#
# ends_with_tool is the right discriminator, and it is the one that
# suppression comment already reaches for in prose: a sleep-cycle BLOCK ends
# with a Bash tool call to interruptible-sleep.sh (ends_with_tool=true),
# while a text-death ends on text (false). Severity was a proxy for that.
#
# MEASURED before widening (guard-1917/guard-5792, run against the real
# population): over 1014 BLOCK invocations in core/logs/stop-hook-timing.jsonl
# (2026-06-20..07-06, six agents), severity=high fired 0 times -- the gate was
# dead -- while trailing_prose/low accounts for 35 (3.5%), about 2/day
# fleet-wide. This widening admits those 35 and nothing else: marker=none
# (3 records) and the 976 empty-severity records are untouched.
#
# Cross-agent concurrency: alpha and bravo stop-hooks can fire simultaneously
# (e.g., parallel autocompact). Bare open(a) interleaves records and corrupts
# the line-delimited format. Route through _fileops.locked_append_jsonl which
# acquires .lock + snapshots history + atomic-writes. Fix per alpha F-001
# finding (msg-20260504-223622-alpha-727,  cross-agent fresh-eyes).
if [ -n "$TTD_MARKER" ] && { [ "$TTD_SEVERITY" = "high" ] || \
     { [ "$TTD_MARKER" = "trailing_prose" ] && [ "$TTD_ENDS_WITH_TOOL" = "false" ]; }; }; then
    TTD_NOW="$(date +%Y-%m-%dT%H:%M:%S)"
    TTD_MARKER="$TTD_MARKER" TTD_SEVERITY="$TTD_SEVERITY" TTD_EVIDENCE="$TTD_EVIDENCE" \
    TTD_ENDS_WITH_TOOL="$TTD_ENDS_WITH_TOOL" \
    TTD_NOW="$TTD_NOW" TTD_AGENT="$HOOK_AGENT" TTD_SID="$HOOK_SID" \
    TTD_LOG="$WORLD_DIR/loop-death-detections.jsonl" \
    TTD_CORE_SCRIPTS="$PROJECT_ROOT/core/scripts" \
    $PY -c "
import json, os, sys
sys.path.insert(0, os.environ['TTD_CORE_SCRIPTS'])
from _fileops import locked_append_jsonl
rec = {
    'timestamp': os.environ['TTD_NOW'],
    'agent': os.environ['TTD_AGENT'],
    'session_id': os.environ['TTD_SID'],
    'marker': os.environ['TTD_MARKER'],
    'evidence_snippet': os.environ.get('TTD_EVIDENCE', ''),
    'severity': os.environ['TTD_SEVERITY'],
    # Records WHICH arm admitted this row: 'false' here beside severity='low'
    # is the trailing_prose arm; a 'high' row is the original arm ().
    'ends_with_tool': os.environ.get('TTD_ENDS_WITH_TOOL', ''),
}
locked_append_jsonl(os.environ['TTD_LOG'], rec)
" 2>/dev/null || true
fi
_T_AFTER_TTD=$(date +%s%3N)
# The detector's verdict, on its own log line (), for stop-hook-analyze.sh: it may suppress a main-path
# BLOCK streak as a sleep-cycle ONLY on verdict=tool. tool = the turn ended on a tool call AND the detector did not
# admit it to the ledger above (severity high); text = it ended on text or was admitted; unknown = no detector, a
# timeout or an error (TTD_ENDS_WITH_TOOL empty), which the analyzer reads as "not vouched for", never as a
# sleep-cycle. Its own token, never BLOCK or ALLOW: the streak counters match those two words, and the BLOCK line
# above keeps its shape for every reader of this log.
case "$TTD_ENDS_WITH_TOOL" in
    true)  [ "$TTD_SEVERITY" = "high" ] && _TTD_VERDICT=text || _TTD_VERDICT=tool ;;
    false) _TTD_VERDICT=text ;;
    *)     _TTD_VERDICT=unknown ;;
esac
echo "$(date +%Y-%m-%dT%H:%M:%S) TTD sid=$HOOK_SID agent=$HOOK_AGENT verdict=$_TTD_VERDICT" >> "$LOG" 2>/dev/null || true

# Context-aware BLOCK payload (session 58 alpha-stopping follow-up). Stop
# fires for two distinct reasons: (1) autocompact end-of-turn, (2) a text
# summary terminated the turn without Skill(aspirations). Both need the same
# re-entry instruction, but the checkpoint snapshot helps the LLM reconcile
# phase_completed without re-reading the file.
#
# CRITICAL — DO NOT add per-phase hint strings here (tried and reverted
# 2026-04-24). phase_completed only takes three values: verify, state_update,
# learning_gate — written by _checkpoint_refresh in iteration-close.sh, once
# in each of those phases. Anything else (productivity, selected, unknown) is not
# produced by this codebase. Per-phase messaging (a) implied coverage of
# non-existent states and (b) added cognitive load for future readers. The
# uniform "call Skill(aspirations); here is the checkpoint" form is enough —
# the LLM resolves phase semantics from the checkpoint + Phase -1 logic.
#
# --- Driver mode (deterministic loop driver, opt-in via session/driver-mode) ---
# When present, aspirations-driver.py sequences the loop in CODE: it encodes the step that just
# finished (findings.json -> knowledge tree) and emits the NEXT bounded execute step as this hook's
# decision payload, replacing the model-navigated Skill(aspirations) re-entry below. Fail-safe: on
# any driver error, fall through to the default payload so a runner is never stranded.
if [[ -f "$HOOK_AGENT_DIR/session/driver-mode" ]]; then
    if HOOK_AGENT_DIR="$HOOK_AGENT_DIR" HOOK_AGENT="$HOOK_AGENT" HOOK_SID="$HOOK_SID" \
        $PY "$(cd "$(dirname "$0")" && pwd)/aspirations-driver.py"; then
        exit 0
    fi
fi

# Python generates the full JSON so string content from the checkpoint (goal
# IDs, phase values) cannot corrupt the decision payload via shell escaping.
# --- Loop-exhaustion ladder (, USER DIRECTIVE) ---------------------
# The streak block further down COMPUTES the right predicate and can only nag
# with it; it printed correctly 11 times through a 2h21m livelock while the
# loop had no other legal move than to iterate emptily. This call makes the
# same predicate ACTIONABLE. Two rungs, both script-gated in
# loop_exhaustion_fence.py::decide so the model supplies no input and cannot
# elect a stop because it feels done: `pause` adds a directive to end the turn
# on a REGISTERED external-wait sleep (no write, fully reversible), `stop`
# writes stop-target-mode + stop-requested so Phase -1.4 runs the ordinary
# graceful stop.
#
# FAIL-OPEN AND NON-BLOCKING: `|| true` plus a fence that exits 0 on every
# unreadable input, so the hook's decision below is byte-identical to today's
# whenever the fence holds. It does NOT change the BLOCK/ALLOW decision — it
# only appends to the reason string, exactly like ttd_msg and streak_msg.
EXHAUSTION_MSG=""
if [ -n "$HOOK_AGENT" ]; then
    EXHAUSTION_MSG="$(MIND_AGENT="$HOOK_AGENT" HOOK_SID="$HOOK_SID" HOOK_LOG="$LOG" \
        bash "$CORE_ROOT/scripts/loop-exhaustion-fence.sh" 2>/dev/null || true)"
fi

# --- Context sensor beside the harness marker (guard-6380) -------------------
# The harness injects `<total_tokens>N tokens left</total_tokens>` into every
# turn, and it can read 0 while the framework's own sensor reads zone=normal
# with 200k headroom (measured 2026-09-09 alpha; recurred 2026-09-15
# zeta: "out of token budget, so no goal work" -> diary frozen -> the
# fence's stop rung -> a half-finished graceful stop). The falsifier already
# existed (context-budget-banner.sh; independent writer = the statusLine hook,
# guard-6255) but ran INSIDE the iteration battery -- downstream of the "no work
# this tick" decision it exists to falsify. This hook runs at EVERY turn-end,
# including the wakeup ticks the battery never sees, but the line rides BLOCK
# reasons ONLY: an ALLOW turn-end exits 0 with no payload, so it carries none
# (, ).
# A SCOPED CALL, NEVER A RE-FORMAT (guard-2676): the banner text is a contract
# with BANNER_RE in abbreviated-obligation-audit.py. Fail-open: empty on any
# error, and it only appends to the reason string -- never to the decision.
CTX_MSG=""
if [ -n "$HOOK_AGENT" ]; then
    # MIND_SID lets the banner read THIS session's own copy when it has one,
    # instead of the agent-wide file's last-writer reading ().
    CTX_MSG="$(MIND_AGENT="$HOOK_AGENT" MIND_SID="$HOOK_SID" \
        bash "$CORE_ROOT/scripts/context-budget-banner.sh" 2>/dev/null || true)"
fi

# --- Loop profile () ---------------------------------------------------
# A Mind whose profile.yaml selects game-character runs Skill('character-loop'),
# never the aspirations loop, so the refusal below names that skill instead. Only
# the reason's opening sentence changes; every gate above and every line appended
# after it is the same for both. loop-profile-get.sh is pure bash and prints fleet
# on anything it cannot read, which is today's payload.
# Contract: core/config/conventions/character-loop.md section 6.
LOOP_PROFILE="$(bash "$CORE_ROOT/scripts/loop-profile-get.sh" "$HOOK_AGENT_DIR" 2>/dev/null || echo fleet)"

# --- Reducer continue rail () ----------------------------------------
# Zak-Code answers a reason that NAMES a skill by delivering that skill's whole body as the
# re-entry message (ADR-0187/0190): the reducer reason below names Skill('aspirations'), so one
# text-only turn end cost one 56K-char body (5 in 3 min 32 s on a member's first DEV run, $0.66 of
# $3.81). The worker-net branch above already answers a Zak-Code `completed` end with a rail that
# names no skill (). This hands the reducer the same, with the same inputs: Zak-Code's
# Stop input carries `iterations` (an int; Claude Code's has none). The DECISION is made in the
# payload below, because its bound is the no-phase-advance streak it already computes: a rail
# answered by replies that move no phase ends at STALL_THRESHOLD BLOCKs and the skill reason
# returns, so an idle rail is bounded by the one predicate this hook already owns (guard-2783)
# and not by a model-call count a tool call of any kind can reset ().
# Unparseable input leaves both empty, which is today's reason.
_RD_IN=""
if [ -n "$PY" ]; then
    _RD_IN="$(printf '%s' "$STDIN_JSON" | $PY -c "import sys,json
d = json.load(sys.stdin)
i = d.get('iterations')
print(i if type(i) is int and i >= 0 else '-', d.get('stop_reason') or '-')" 2>/dev/null || true)"
fi
_RD_ITER="${_RD_IN%% *}"
_RD_STOP="${_RD_IN#* }"
case "$_RD_ITER" in ''|*[!0-9]*) _RD_ITER="" ;; esac

HOOK_AGENT_DIR="$HOOK_AGENT_DIR" HOOK_AGENT="$HOOK_AGENT" \
TTD_MARKER="$TTD_MARKER" TTD_SEVERITY="$TTD_SEVERITY" \
HOOK_LOG="$LOG" HOOK_SID="$HOOK_SID" STALL_THRESHOLD="${STALL_THRESHOLD:-3}" \
EXHAUSTION_MSG="$EXHAUSTION_MSG" CTX_MSG="$CTX_MSG" LOOP_PROFILE="$LOOP_PROFILE" \
RD_ITER="$_RD_ITER" RD_STOP="$_RD_STOP" \
$PY - <<'PYEOF'
import datetime, json, os, pathlib

agent_dir = pathlib.Path(os.environ["HOOK_AGENT_DIR"])
agent     = os.environ["HOOK_AGENT"]

# Checkpoint context — just the raw goal_id + phase_completed. Let the LLM
# interpret; do not add per-phase narrative. Fail-open on corrupt checkpoint.
cp_context = ""
cp_path = agent_dir / "session" / "iteration-checkpoint.json"
if cp_path.exists():
    try:
        cp = json.loads(cp_path.read_text(encoding="utf-8"))
        gid = cp.get("goal_id", "")
        pc  = cp.get("phase_completed", "") or "unknown"
        if gid:
            cp_context = f" Last checkpoint: goal={gid} phase_completed={pc}."
    except Exception:
        pass

# Compact-checkpoint note — pre-existing behavior preserved.
compact_msg = ""
if (agent_dir / "session" / "compact-checkpoint.yaml").exists():
    compact_msg = " Encoding checkpoint saved -- Phase -0.5c will process it on re-entry."

# Trailing-text detector diagnostic (, rb-629, guard-454, rb-670, guard-462).
# Layer-C observability — surface the specific anti-pattern marker the
# detector flagged in the assistant turn that triggered this Stop. Marker
# names live in world/scripts/trailing-text-detector.py:
# user_directive_rationalization (Shape α′, 2026-05-01 — see guard-462),
# insight_block, phase_summary, next_step_narration, trailing_prose
# (the original four — see guard-454). Only emitted on
# severity=high so low/medium signals stay out of the BLOCK message.
ttd_msg = ""
ttd_marker = os.environ.get("TTD_MARKER", "")
ttd_severity = os.environ.get("TTD_SEVERITY", "")
if ttd_severity == "high" and ttd_marker:
    ttd_msg = f" TRAILING-TEXT PATTERN: {ttd_marker} -- see guard-454."

# Consecutive-BLOCK streak (). This hook writes every BLOCK to its own
# log with agent+sid and never read it back, so a session that had already failed
# against this exact string N times was handed it an N+1th time with nothing new
# in it. The message is identical at streak 1 and streak 200.
#
# THIS ADDS ONE LINE AND NOTHING ELSE. It is not an allow path: the hook still
# BLOCKs at every streak length, and the "BLOCK unconditionally. No counter. No
# tiers. No safety valve." contract at the top of this file is untouched. It sets
# no signal, writes no file, and adds no config key -- STALL_THRESHOLD is the
# env-with-default convention stop-hook-analyze.sh already uses, with the
# SAME meaning and the same default of 3 ("consecutive BLOCKs"), so raising it
# moves the after-the-fact analyzer and this in-the-moment message together.
# The two can still disagree, deliberately: the analyzer bounds its streak by a
# WALL-CLOCK window (STALL_WINDOW_SEC, 300s) and this bounds it by PHASE
# ADVANCE. A slow loop that is genuinely progressing trips the clock and not
# this; that is the intended difference, not drift to be reconciled.
#
# COUNTED AGAINST PHASE ADVANCE, NOT WALL TIME, which is what keeps it off a
# healthy loop: a loop that is advancing writes its diary between turns, and that
# resets the count however often it blocks. The phase-advance signal is the
# execution diary's MTIME -- this system's OWN predicate (recovery-gate.sh
# condition 2.7, : appended at every Phase start/end at sub-minute
# granularity, and it survives stop-hook interruptions because phase-end is
# written before the LLM yields the turn) rather than a second predicate invented
# here for the same question (guard-2783). An mtime stat is also not a store read,
# so this stays off the daemon and out of the hook's latency budget.
#
# FAIL-OPEN BY CONSTRUCTION: every read is inside the try, so an absent log,
# absent diary, unreadable either, or unparseable line all leave streak_msg == ""
# and the reason string byte-identical to today's.
streak_msg = ""
streak = None   # None = not measured (any read failed): the rail below then stays off
try:
    threshold = int(os.environ.get("STALL_THRESHOLD") or 3)
except (TypeError, ValueError):
    threshold = 3
try:
    sid = os.environ.get("HOOK_SID", "")
    advanced = datetime.datetime.fromtimestamp(
        (agent_dir / "session" / "execution-diary.jsonl").stat().st_mtime)
    # Trailing space anchors the sid so a prefix cannot match a longer one.
    #
    # The match is on " BLOCK " so it accepts both writers' shapes, but this
    # payload is REDUCER-ONLY in practice: the worker-net gate logs its own
    # BLOCK and then `exit 0`s before reaching here, so a worker Body never
    # emits this line (its net prints a Skill(worker-loop) message instead).
    # Matching both shapes is deliberate and inert -- a sid belongs to one Body
    # for its whole life, so a reducer's sid can never collect a worker's rows,
    # and the broader match cannot over-count while it stays that way.
    needle = "sid=" + sid + " "
    streak = 0
    for line in pathlib.Path(os.environ.get("HOOK_LOG", "")).read_text(
            encoding="utf-8", errors="replace").splitlines():
        if " BLOCK " not in line or needle not in line:
            continue
        try:
            when = datetime.datetime.fromisoformat(line.split(" ", 1)[0])
        except ValueError:
            continue
        if when >= advanced:
            streak += 1
    if sid and streak >= threshold:
        streak_msg = (
            f" STALL: this is BLOCK #{streak} for this session with NO phase"
            f" advance since {advanced.strftime('%Y-%m-%dT%H:%M:%S')}"
            f" (execution-diary mtime). Repeating the same re-entry has not been"
            f" working -- read the checkpoint above and change approach rather"
            f" than re-issuing it unchanged."
        )
except Exception:
    streak_msg = ""

# Loop-exhaustion ladder verdict (). Computed OUTSIDE this payload by
# core/scripts/loop-exhaustion-fence.sh, which owns any write; empty whenever
# the fence holds, which is the overwhelming majority of turns.
_em = (os.environ.get("EXHAUSTION_MSG") or "").strip()
exhaustion_msg = (" " + _em) if _em else ""

# Context sensor line (guard-6380): the falsifier for the harness token marker,
# computed OUTSIDE this payload by context-budget-banner.sh. Reason-only.
_cm = (os.environ.get("CTX_MSG") or "").strip()
ctx_msg = (" " + _cm) if _cm else ""

if os.environ.get("LOOP_PROFILE") == "game-character":
    # Skill('character-loop') is the only skill this opening names in the Skill(...)
    # form: Zak-Code delivers the first such mention and resolves the deadman sentinel
    # to it (ADR-0187), and its negation test reads only the word right before
    # "Skill(", so a "does NOT run Skill(x)" would still count as a live mention.
    opening = (
        "Turn ended without a character-loop step. Your FIRST action MUST be: "
        "Skill('character-loop'), then resume its loop with: bash "
        "core/scripts/character-next.sh (Bash timeout 600000 ms). This Mind does not run "
        "the aspirations loop."
    )
elif os.environ.get("LOOP_PROFILE") == "v2":
    # Here, too, one mention in the Skill(...) form and no second one.
    opening = (
        "Turn ended without a v2-run step. Your FIRST action MUST be: Skill('v2-run'), then do "
        "what it says; a round that still runs gives way to the new one. This Mind does not run "
        "the aspirations loop."
    )
else:
    opening = (
        "Turn ended without a Skill(aspirations) re-entry (autocompact OR a text "
        "summary terminated the turn). Your FIRST action MUST be: Skill('aspirations') "
        "with args='loop'. Do NOT manually select goals. Do NOT run Bash commands "
        "first. Call the Skill tool IMMEDIATELY."
    )

# Reducer continue rail (). A fleet-profile Zak-Code input (RD_ITER is its int
# `iterations`) whose stop_reason is plain `completed` gets a reason that names no skill, so
# Zak-Code sends it as a rail and does not deliver the 56K-char skill body. It keeps the skill
# reason above for: Claude Code input (no iterations), a degraded stop reason, a state file that
# cannot be read or written, a streak that could not be measured, and a BLOCK that is
# STALL_THRESHOLD or more in a row with no phase advance (the bound: an idle rail ends here,
# whatever its replies did). The previous count is read BEFORE it is replaced, and replaced on
# every Zak-Code BLOCK, so a later turn is judged against this one.
rail = "skill"
_it = os.environ.get("RD_ITER", "")
if _it.isdigit():
    _it = int(_it)
    _state = agent_dir / "sessions" / os.environ.get("HOOK_SID", "") / "reducer-last-block"
    _prev = ""
    try:
        if _state.exists():
            _prev = "unreadable"
            for _ln in _state.read_text(encoding="utf-8").splitlines():
                if _ln.startswith("iterations=") and _ln[11:].isdigit():
                    _prev = _ln[11:]
                    break
    except Exception:
        _prev = "unreadable"
    if (os.environ.get("RD_STOP") == "completed"
            and os.environ.get("LOOP_PROFILE") not in ("game-character", "v2")
            and streak is not None and streak < threshold and _prev != "unreadable"
            and (_prev == "" or _it < int(_prev) or _it - int(_prev) > 1)):
        rail = "continue"
    try:
        _state.parent.mkdir(parents=True, exist_ok=True)
        _tmp = _state.with_name(_state.name + ".tmp." + str(os.getpid()))
        _tmp.write_text("iterations=%d\n" % _it, encoding="utf-8")
        os.replace(_tmp, _state)
    except Exception:
        rail = "skill"      # unrecorded, the NEXT BLOCK could not tell a rail that did not take
if rail == "continue":
    opening = (
        "Turn ended on a text reply instead of a tool call. That is not a stop, and it is "
        "not a reason to start the pass over: carry on from the exact step you were on, and "
        "make your next action a tool call that does the work; an echo is not a step. "
        "Do NOT write a text summary first; this loop never gives a final answer."
    )
    _rail_opening = opening

reason = (
    opening
    + cp_context
    + f" Agent: {agent}. Prefix all Bash with MIND_AGENT={agent}."
    + compact_msg
    + ttd_msg
    + streak_msg
    + exhaustion_msg
    + ctx_msg
)
# The rail's whole point is that the reason names no skill. A line appended above that did would
# turn it back into a skill delivery with the rail's label on it, so the label follows the text.
if rail == "continue" and ("Skill(" in reason or "use_skill(" in reason):
    rail = "skill"
    reason = reason.replace(_rail_opening, (
        "Turn ended without a Skill(aspirations) re-entry (autocompact OR a text "
        "summary terminated the turn). Your FIRST action MUST be: Skill('aspirations') "
        "with args='loop'. Do NOT manually select goals. Do NOT run Bash commands "
        "first. Call the Skill tool IMMEDIATELY."), 1)
if os.environ.get("RD_ITER", "").isdigit():
    try:   # a RAIL line, never a BLOCK line: the streak above counts every " BLOCK " row
        with open(os.environ.get("HOOK_LOG", ""), "a", encoding="utf-8") as _lf:
            _lf.write("%s RAIL gate=reducer sid=%s agent=%s rail=%s stop=%s\n" % (
                datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                os.environ.get("HOOK_SID", ""), agent, rail, os.environ.get("RD_STOP", "-")))
    except Exception:
        pass

# The deadman net, armed by the harness itself where the hook contract has a wake-up slot
# (Zak-Code ADR-0102 `wakeup`; ADR-0187 composes the sentinel from the skill this reason
# names). Emitted UNCONDITIONALLY, exactly like the parked/closed lines above: Claude Code
# ignores keys it does not define (visible only under --debug as "unrecognized keys"), so
# this payload is ONE document on every harness and the hook never asks which one fired it.
# An extension in a framework payload is ADDITIVE and never load-bearing (2026-09-18).
print(json.dumps({
    "decision": "block",
    "reason": reason,
    "wakeup": {"prompt": "<<autonomous-loop-dynamic>>", "delay_seconds": 600},
}))
PYEOF

# --- Emit timing record (, fail-open) ---
# One JSONL record per BLOCK invocation. Step deltas localize the slow step
# under Claude Code 2.1.133 (8.4s observed vs 2.5s on standalone runs). The
# decision payload above has already been printed to stdout via PYEOF, so
# the hook's decision is committed before this fires. Failure here is
# silent (2>/dev/null + || true) and cannot affect the BLOCK decision.
_T_END=$(date +%s%3N)
T0="$_T0" T_AI="${_T_AFTER_INSIGHTS:-0}" T_AH="${_T_AFTER_HOUSEKEEPING:-0}" \
T_AG="${_T_AFTER_GATES:-0}" T_AT="${_T_AFTER_TTD:-0}" T_END="$_T_END" \
TIMING_LOG="$TIMING_LOG" HOOK_AGENT="$HOOK_AGENT" HOOK_SID="$HOOK_SID" \
TTD_SEVERITY="${TTD_SEVERITY:-}" TTD_MARKER="${TTD_MARKER:-}" \
$PY -c "
import json, os, datetime
def _i(k):
    try: return int(os.environ.get(k,'0') or 0)
    except: return 0
T0=_i('T0'); T_AI=_i('T_AI'); T_AH=_i('T_AH'); T_AG=_i('T_AG')
T_AT=_i('T_AT'); T_END=_i('T_END')
rec = {
    'timestamp': datetime.datetime.now().isoformat(timespec='seconds'),
    'agent': os.environ.get('HOOK_AGENT',''),
    'session_id': os.environ.get('HOOK_SID',''),
    'decision': 'block',
    'ttd_severity': (os.environ.get('TTD_SEVERITY','') or None),
    'ttd_marker': (os.environ.get('TTD_MARKER','') or None),
    'capture_insights_ms': (T_AI - T0) if T_AI else None,
    'housekeeping_ms': (T_AH - T_AI) if (T_AH and T_AI) else None,
    'gates_ms': (T_AG - T_AH) if (T_AG and T_AH) else None,
    'ttd_ms': (T_AT - T_AG) if (T_AT and T_AG) else None,
    'decision_payload_ms': (T_END - T_AT) if T_AT else None,
    'total_ms': T_END - T0,
}
with open(os.environ['TIMING_LOG'], 'a', encoding='utf-8') as f:
    f.write(json.dumps(rec) + '\n')
" 2>/dev/null || true

exit 0
