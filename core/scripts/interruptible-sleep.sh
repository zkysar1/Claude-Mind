#!/usr/bin/env bash
# IRREDUCIBLY LOCAL -- per-Bash-call latency budget / hook / session-state critical path. Keep local: never add MCP or remote-service indirection here (a localhost daemon hop, where already present, is the maximum).
# Interruptible sleep with 1s-granularity signal polling.
# Usage: interruptible-sleep.sh <seconds>
#
# Exit codes (semantics matter — Phase -0.5e branches on them):
#   0 = natural completion OR /stop signal detected (stop-loop, stop-requested)
#   1 = bad arguments
#   2 = wake-on-signal — a state change occurred that should break backoff
#       early. Specifically: blocker-cleared or pq-resolved was written.
#       The caller should clear blocked_sleep_until and run a light-precheck
#       pass instead of continuing to sleep. See aspirations/SKILL.md
#       Phase -0.5e ELSE branch for exit-2 handling.
#
# Signal files are CONSUMED when detected (one-shot). The writer is
# responsible for ensuring the signal is meaningful before setting it.
#
# WRITER STATUS (session-50  + ): both signals now wired.
#   blocker-cleared: written by blocker-recheck.py main() after _wm_set_blockers
#     when cleared>0.
#   pq-resolved: written by /respond skill after transitioning a pq to
#     status:answered or status:superseded (see .claude/skills/respond/SKILL.md).
# The session.py VALID_SIGNALS set includes both names; downstream writers only
# need to call session-signal-set.sh <name>.
source "$(dirname "${BASH_SOURCE[0]}")/_paths.sh"

SECONDS_TO_SLEEP="${1:?Usage: interruptible-sleep.sh <seconds>}"
STOP_FILE="$AGENT_DIR/session/stop-loop"
STOP_REQ_FILE="$AGENT_DIR/session/stop-requested"
BLOCKER_CLEARED_FILE="$AGENT_DIR/session/blocker-cleared"
PQ_RESOLVED_FILE="$AGENT_DIR/session/pq-resolved"
# Change 2: quiescence wake signals. Intended to break long quiescent sleeps
# early when external state changes so the agent doesn't sleep through
# actionable signal. WRITERS NOT YET WIRED — until a future PR teaches
# board.py, the email-poll path, and aspirations.py (on claim release) to
# set these files, the polling loop below never observes them and a
# quiescent sleep simply runs its full duration. The conservative default.
# Consumed (rm -f) on detect like the existing blocker-cleared / pq-resolved
# signals. Signal file names are the contract — renames require coordinated
# edits to: this file, core/scripts/session.py VALID_SIGNALS, and
# core/config/session-manifest.yaml (recovery_action: clear entry).
BOARD_ACTIVITY_FILE="$AGENT_DIR/session/board-activity"
EMAIL_RECEIVED_FILE="$AGENT_DIR/session/email-received"
CLAIM_RELEASED_FILE="$AGENT_DIR/session/goal-claim-released"
PERCEPTION_RECEIVED_FILE="$AGENT_DIR/session/perception-received"
# member-line wake (): a member's line reaches the Mind through the
# harness's workspace say inbox (<project root>/.say, single slot — Zak-Code
# say_inbox.py). The harness delivers a pending say only at an ITERATION
# boundary, and a boundary never fires inside one foreground call: a wait that
# runs to its full duration swallows the line for up to MAX_WAIT_S (measured
# 540.7 s and 277.8 s on the D8' run,  replay). This polls the inbox
# directly so the wait ends at once. BLOCKER class: a person spoke, the one
# thing that must break any sleep, quiescent or not. NOT consumed here — the
# harness owns exactly-once delivery (read_say deletes); consuming it would
# lose the line. MIND_SAY_FILE is the TEST seam (unset in production), the
# same pattern as MIND_AGENT_DIR in _paths.sh: PROJECT_ROOT resolves from the
# script's own location, so a test cannot point it at a tmp root otherwise.
SAY_FILE="${MIND_SAY_FILE:-$PROJECT_ROOT/.say}"
# urgent-event wake (): the vessel queues the events it wants answered (a person speaks, danger, a goal
# ends) in <project root>/.observation-urgent, apart from the reading in .observation (Zak-Code
# observation_inbox.py). The harness DELETES the queue when it hands it over at an iteration boundary, so a file
# still there has not reached the Mind. The signal that came with it is not enough: an event that lands while the
# model writes the wait's command carries a signal older than this call, which is read as stale. Polled like
# .say and never consumed here. `.observation` is NOT polled: the harness may leave a reading staged for 30 s after a
# delivery, and a wait that ended on it would spin.
URGENT_FILE="$PROJECT_ROOT/.observation-urgent"
URGENT_SEEN=0

# ─── SIGNAL SYNC SITES — MEASURED, NOT THREE () ───────────────────
# guard-374 says a new wake signal is a THREE-site change (session.py
# VALID_SIGNALS, session-manifest.yaml recovery_action, the consuming script).
# That undercounts. Measured 2026-09-13 (zeta, uname -r 6.8.0-139-generic)
# by grepping three EXISTING signals as positive controls — email-received,
# goal-claim-released, blocker-cleared — the live non-test surface is SEVEN:
#   1. core/scripts/session.py                 VALID_SIGNALS (the writer gate)
#   2. core/scripts/session-signal-exists.sh   case stmt + error text
#                                              (its own header calls itself a
#                                              "LOAD-BEARING MIRROR"; guard-374
#                                              does not name it at all)
#   3. core/config/session-manifest.yaml       recovery_action: clear
#   4. THIS FILE                               *_FILE var + poll line + class
#   5. core/scripts/quiescence-cycle-cache.py  BLOCKER_SIGNAL_FILES
#   6. core/scripts/dry-idle-cycle-cache.py    the pending-signal tuple
#   7. core/scripts/_wake_signals.py           the signal contract docstring
# Plus tests: tests/test_interruptible_sleep_signal_class.sh,
# mind_api/tests/test_runtime_tier_c.py.
# Miss #2 and a writer is accepted while the presence check rejects the name;
# miss #5/#6 and the signal never breaks a quiescence or dry-idle sleep — which
# is silent, because the sleep still LOOKS correct and simply never wakes.
# Re-derive rather than trust this list: grep an existing signal name, do not
# grep the one you are adding (it is absent by construction, so it can only
# ever return the sites you already edited — the count confirms itself).

HEARTBEAT_TICK_SCRIPT="$(dirname "${BASH_SOURCE[0]}")/heartbeat-tick.sh"

# ─── Wake-signal classes (Magic Wand #2, alpha session-60) ───────────────
#
# WAKE_BLOCKER_SIGNALS (always exit 2 once outside debounce window):
#   blocker-cleared, pq-resolved, email-received, perception-received
#   These represent state changes that genuinely unblock work — a goal
#   waiting on a blocker can now run, a pending question got answered, the
#   user replied. Sleeping past these wastes wall-clock the agent could be
#   spending on the unblocked path.
#
# WAKE_INFORMATIONAL_SIGNALS (consume the file but DO NOT exit 2 during
# QUIESCENCE_SLEEP=1):
#   board-activity, goal-claim-released
#   These represent partner activity. They're useful in normal backoff
#   (the partner just finished something, so re-evaluate the queue), but
#   during APPROVED quiescence they fragment the sleep without unblocking
#   anything we can act on. Quiescence is structurally user-gated by
#   definition — partner activity doesn't change that. Consuming the
#   file (one-shot semantics) is preserved so the next sleep starts clean.
#
# QUIESCENCE_SLEEP=1: caller signals this is a quiescence-approved sleep
# (B6.5 path). Set by aspirations-all-blocked when the quiescence gate
# returned rc=0. In that mode, only blocker-class signals exit 2;
# informational signals are demoted to "consume only" — the debounce
# machinery is bypassed entirely (no file read, no file write, no exit).
# The early-return at the top of handle_wake_signal enforces this;
# DO NOT move that branch below the debounce block — that would
# write to .wake-debounce-mtime even when no wake fired, polluting
# the debounce timeline for blocker-class signals later in the sleep.
# QUIESCENCE_SLEEP unset / 0: classic backoff sleep. All wake signals
# behave the same way (exit 2 outside debounce window).
#
# DRY_SLEEP=1 (-c, Layer 3): caller signals this is a dry-idle
# backoff sleep (zero executable goals + quiescence denied/na). Triggers the
# SAME Tier-A background-job registration as QUIESCENCE_SLEEP (stop-hook
# Gate 2.6 ALLOWs the turn-end so the sleep paces its full duration —
# guard-967 registered-mechanism requirement) but does NOT demote
# informational wake signals: in the dry state, partner board activity and
# claim releases are exactly the signals that may create claimable work, so
# they keep their classic exit-2 behavior (criterion 4). Mutually exclusive
# with QUIESCENCE_SLEEP by construction (_dry_idle.is_dry_state returns False
# whenever quiescence approved); if both are ever set, quiescence naming wins.
#
# EXTERNAL_WAIT=1 (): caller signals this is a MID-GOAL sleep while
# waiting on a long external command the agent legitimately started and must
# see the result of (e.g. the ~32min daemon-safe full test suite before a deep
# code close). Unlike QUIESCENCE_SLEEP (all-blocked) and DRY_SLEEP (empty
# queue) — both IDLE-scoped — this covers the mid-Phase-4 wait that had NO
# sanctioned pacing: a bare interruptible-sleep registers no background job, so
# `background-jobs.sh has-pending` returns rc=1, stop-hook Gate 2.6 sees no
# pending job and BLOCKs the turn-end, and the loop re-enters immediately —
# busy-spinning ~20 turns over a 32min wait (foxtrot felt-sense measurement,
# 2026-07-19). EXTERNAL_WAIT triggers the SAME Tier-A background-job
# registration (job type external-wait-sleep) so Gate 2.6 ALLOWs the turn-end
# and the sleep paces its full duration. Wake-signal behavior is CLASSIC like
# DRY_SLEEP (no informational demotion). NOTE: prefer backgrounding the command
# (run_in_background) and ending the turn so the harness auto-notifies on
# completion (guard-1230); use EXTERNAL_WAIT only when a bounded in-turn sleep
# is the right shape (external state the harness cannot track).
#
# WAKE_BLOCKER_ONLY=1 (): the caller wants ONLY blocker-class signals (and the stop
# signals) to break this sleep. Informational signals (board-activity, goal-claim-released) are
# consumed and the sleep goes on: QUIESCENCE_SLEEP's demotion, below, with none of its
# background-job registration, idle marker or JOIN, so the caller keeps its own pacing. For a
# loop whose idle wait is one foreground call and whose Mind must not spend a model turn on a
# partner's board post (character-loop.py wait()). Unset / 0: every signal behaves as before.
#
# Wake-signal debounce (, prior incident ; tuned ):
# When the partner agent is bursty-active, _wake_signals.touch_peer_signals
# fans out to this agent's session dir on every board post + claim release.
# Without debounce, we wake on every fire (alpha session 60 06:09: 3
# consecutive 0-byte exit-2 sleeps within seconds). The debounce coalesces
# wake signals within WAKE_DEBOUNCE_SECONDS into a single wake. Set to 0
# to disable. Affects ALL wake signals (blocker-cleared,
# pq-resolved, board-activity, email-received, goal-claim-released,
# perception-received);
# stop signals (stop-loop, stop-requested) bypass debounce entirely.
#
# DEFAULT SCALES WITH SLEEP DURATION ():
#   Short sleeps (<= 60s) → 30s floor (preserve existing short-sleep behavior).
#   Long sleeps (> 60s)   → SECONDS_TO_SLEEP / 2 (so a 1800s sleep tolerates
#                            up to one wake every 900s without exiting; a
#                            3600s sleep tolerates one every 1800s).
# Callers MAY override by exporting WAKE_DEBOUNCE_SECONDS=<N> before invoking.
# The bug shape this scaling fixes: idle-tick.sh + aspirations-all-blocked B7.2
# pass long sleeps without overriding the default — partner signal fanout from
# touch_peer_signals (a board post, a claim release) fires every 30s+
# during partner-active periods, exiting 2 on every fire. Pre-fix bravo
# iter-150 worked around manually with WAKE_DEBOUNCE_SECONDS=3600; this makes
# the workaround the default.
if [ -z "${WAKE_DEBOUNCE_SECONDS+x}" ]; then
  if [ "${SECONDS_TO_SLEEP:-0}" -gt 60 ]; then
    WAKE_DEBOUNCE_SECONDS=$(( SECONDS_TO_SLEEP / 2 ))
  else
    WAKE_DEBOUNCE_SECONDS=30
  fi
fi
WAKE_DEBOUNCE_FILE="$AGENT_DIR/session/.wake-debounce-mtime"

# First-fire stale-signal fix (, investigation , alpha
# 2026-05-03 + bravo 2026-05-07 incidents):
# When a signal file (especially board-activity from partner board-post fanout
# via _wake_signals.touch_peer_signals) is sitting in this agent's session/
# at sleep-start AND the debounce file is absent or its window expired, the
# very first iteration (i=0) of the for-loop calls handle_wake_signal, fails
# the debounce check, writes a new mtime, and exits 2 with empty output.
# That short-circuits any sleep > 0 to ~1 second of wall-clock and produces
# the "0-byte output exit 2" symptom alpha observed (3 consecutive bg sleeps
# at session 60 06:09). The  debounce-scaling fix sized the window
# but didn't address the absent-debounce or expired-debounce first-fire path.
#
# Fix: capture SLEEP_START before the for-loop. In handle_wake_signal,
# stat the signal file's mtime BEFORE removing it; if mtime < SLEEP_START
# the file is stale (predates this sleep — the wake event already happened
# in a prior iteration), so consume the one-shot file but DO NOT exit 2.
# Real wake events that arrive mid-sleep have mtime >= SLEEP_START and
# still exit 2 outside the debounce window (semantics preserved).
#
# SLEEP_STALE_BEFORE (): a CALLER that began waiting before this script started (it read
# its queues, started bash, sourced _paths.sh) passes the epoch second it began as the stale
# threshold. A signal written at or after that second is a live wake even when it predates
# SLEEP_START: without it the wake is consumed and thrown away, and the caller sleeps its whole
# wait with the cause already delivered (a second on Linux, several on Windows). Unset: the
# threshold is SLEEP_START, as it always was. Used as given, epoch seconds: a value later than
# this script's own start makes live wakes read as stale, which is the bug it exists to remove.
SLEEP_START=$(date +%s)
STALE_BEFORE="${SLEEP_STALE_BEFORE:-$SLEEP_START}"

# Consume the signal file. If the previous wake was within
# WAKE_DEBOUNCE_SECONDS, return so the for-loop continues sleeping
# (signal still consumed — one-shot semantics preserved). Otherwise
# record the wake time and exit 2 so Phase -0.5e routes to the
# light-precheck branch. Fail-open on any error reading the debounce
# file: missing/corrupt content allows the wake.
#
# Second arg (Magic Wand #2, alpha session-60): signal class. Either
# "blocker" (always exit 2 outside debounce) or "informational" (in
# quiescence mode: consume + return; in normal mode: classic exit 2
# behavior). Default "blocker" preserves prior behavior for any caller.
handle_wake_signal() {
  local file_path="$1"
  local class="${2:-blocker}"
  # Wake-source naming (): the third argument is the signal's name, printed on stdout
  # before the exit so a caller that captures stdout can attribute the wake. Derived from the file
  # path when not given (basename minus the extension).
  local name="${3:-}"
  if [ -z "$name" ]; then
    name="$(basename "$file_path")"
    name="${name%.*}"
  fi

  # Capture file mtime BEFORE removal so we can distinguish stale
  # pre-existing signals from real wake events that arrived mid-sleep.
  # Fail-open: if stat fails (file vanished in a race between [ -f ] and
  # here), file_mtime=0 < SLEEP_START → treat as stale → return 0.
  local file_mtime
  file_mtime=$(stat -c %Y "$file_path" 2>/dev/null || echo 0)

  rm -f "$file_path"

  # Quiescence demotion: during a quiescence-approved sleep, partner
  # activity (informational class) does NOT break the sleep. The signal
  # is consumed (one-shot semantics) and the sleep continues. WAKE_BLOCKER_ONLY=1
  # () asks for the same demotion from a caller that is not in quiescence.
  if [ "$class" = "informational" ] && { [ "${QUIESCENCE_SLEEP:-0}" = "1" ] || [ "${WAKE_BLOCKER_ONLY:-0}" = "1" ]; }; then
    return 0
  fi

  # First-fire stale-signal fix (): if the signal file's mtime
  # predates SLEEP_START, the wake event happened before this sleep began.
  # Consume the one-shot file (preserved behavior) but DO NOT exit 2 —
  # there's no live wake event to break out for. Real wake events
  # arriving mid-sleep have mtime >= SLEEP_START and continue to the
  # debounce check below. STALE_BEFORE is SLEEP_START unless the caller passed
  # SLEEP_STALE_BEFORE (the second its own call began).
  if [ "$file_mtime" -lt "$STALE_BEFORE" ]; then
    return 0
  fi

  if [ "$WAKE_DEBOUNCE_SECONDS" -gt 0 ] && [ -f "$WAKE_DEBOUNCE_FILE" ]; then
    local last_wake now
    last_wake=$(cat "$WAKE_DEBOUNCE_FILE" 2>/dev/null)
    if [[ "$last_wake" =~ ^[0-9]+$ ]]; then
      now=$(date +%s)
      if (( now - last_wake < WAKE_DEBOUNCE_SECONDS )); then
        return 0
      fi
    fi
  fi
  date +%s > "$WAKE_DEBOUNCE_FILE"
  # Name the signal that broke the wait (): one line on stdout before the exit.
  # Callers that capture stdout can attribute the wake; callers that discard stdout are unaffected.
  echo "WAKE_SOURCE $name"
  exit 2
}

# ─── Quiescence bg-job registration (, 2026-07-10) ──────────────
# WHY: during RUNNING quiescence troughs the loop launches THIS script as a
# harness background task and ends its turn (quiescence-cycle-cache.py
# directive; all-blocked B7.2 same shape). stop-hook.sh fires on that
# turn-end and BLOCKs unless an ALLOW gate matches; its Gate 2.6 allows when
# `background-jobs.sh has-pending` is true. The bare bg-sleep was never
# registered in that ledger, so the carve-out never fired and the loop
# fast-spun troughs (~100x idle turns — rb-2541, charlie's 8-iteration
# confirmation; guard-967 pre-fix wording). Registering the sleep as a
# Tier-A background job fires the carve-out: the turn-end is ALLOWed, the
# sleep paces its full duration, and the harness bg-completion notification
# re-invokes the loop (Skill(aspirations) per the cache-HIT directive).
# SAFETY RAILS (per the  spec):
#   - Scoped to QUIESCENCE_SLEEP=1 — hot-path backoff sleeps (5s) never pay
#     the two python spawns (IRREDUCIBLY LOCAL budget preserved; the spawns
#     amortize over an 1800s quiescence sleep).
#   - No orphaned-row hazard: has-pending counts a row ONLY while its PID is
#     alive (background-jobs.py cmd_has_pending strictness, 2026-05-14
#     incidents) — a SIGKILLed sleep leaves a dead-PID row that gates
#     NOTHING; the EXIT/TERM/INT/HUP traps deregister on every catchable
#     exit path (natural end, stop-signal exit 0, wake exit 2, TERM kill).
#   - /stop responsiveness unchanged: stop-loop / stop-requested are polled
#     every 1s by the loop below; detection exits 0 → EXIT trap deregisters
#     → the pending row clears within ~1-2s of a /stop. No orphaned rows.
#   - PID namespace ( class, probed 2026-07-10): on Git Bash/MSYS,
#     $$ is an MSYS pid that Windows python's pid_alive CANNOT see (probe:
#     pid_alive(msys $$)=False while alive; pid_alive(winpid)=True) — so
#     register /proc/$$/winpid when it exists, else $$ (Linux fleet boxes).
#   - completion_check "true" is honest semantics: the job IS the process —
#     PID dead means the sleep finished (exit 0 = completed) — and satisfies
#     has-pending's completion-mechanism requirement. No --output-artifacts:
#     the sleep has no downstream file consumers (guard-333 N/A).
#   - Registration failure fails OPEN to pre-fix behavior (sleep runs
#     unregistered; that one cycle spins as before). stderr NOT suppressed
#     (rb-400); stdout silenced only to keep the bg task output clean.
_QS_BGJOBS_SCRIPT="$(dirname "${BASH_SOURCE[0]}")/background-jobs.sh"
_QS_JOB_ID=""
# Idle-sleep marker (): "<pid> <wake_epoch> <job-id>". Written beside
# the registration for the two IDLE classes (quiescence / dry) and retired by
# the same trap chain. It makes the launch IDEMPOTENT: a second idle launch
# while the first is alive JOINS it -- registers nothing, sleeps only until
# the existing wake time. Measured need (coach, 2026-09-03 03:04Z): a harness
# with no run_in_background timed out the launch call five times and each
# retry spawned another 1800s sleep process (three live at once). The retry
# reflex is the model's; absorbing it belongs to the script.
_QS_ACTIVE_FILE="$AGENT_DIR/session/.idle-sleep-active"
_QS_JOINED=0
_qs_deregister() {
  if [ -n "$_QS_JOB_ID" ]; then
    bash "$_QS_BGJOBS_SCRIPT" deregister --id "$_QS_JOB_ID" >/dev/null || true
    _QS_JOB_ID=""
  fi
  # Retire the marker only when it still names THIS process (a joiner never
  # owns it; a newer registrant may have replaced it).
  if [ -f "$_QS_ACTIVE_FILE" ] && [ "$(cut -d' ' -f1 "$_QS_ACTIVE_FILE" 2>/dev/null)" = "$$" ]; then
    rm -f "$_QS_ACTIVE_FILE"
  fi
}
_qs_iso() { date -d "@$1" +%FT%T 2>/dev/null || date -r "$1" +%FT%T 2>/dev/null || echo "$1"; }
if [ "${QUIESCENCE_SLEEP:-0}" = "1" ] || [ "${DRY_SLEEP:-0}" = "1" ]; then
  if [ -f "$_QS_ACTIVE_FILE" ]; then
    _act_pid=""; _act_wake=""; _act_id=""
    read -r _act_pid _act_wake _act_id < "$_QS_ACTIVE_FILE" || true
    _now=$(date +%s)
    if [[ "$_act_pid" =~ ^[0-9]+$ ]] && [[ "$_act_wake" =~ ^[0-9]+$ ]] \
       && [ "$_act_pid" != "$$" ] && kill -0 "$_act_pid" 2>/dev/null \
       && [ "$_act_wake" -gt "$_now" ]; then
      SECONDS_TO_SLEEP=$(( _act_wake - _now ))
      _QS_JOINED=1
      echo "idle-sleep JOINED: job ${_act_id:-?} pid $_act_pid is already sleeping -- this call registers nothing and waits ${SECONDS_TO_SLEEP}s (wake_at $(_qs_iso "$_act_wake"))"
    else
      rm -f "$_QS_ACTIVE_FILE"   # stale: dead pid or elapsed wake time
    fi
  fi
fi
if [ "$_QS_JOINED" = "1" ]; then
  :   # joined the live idle sleep above: no traps, no row, no marker
elif [ "${QUIESCENCE_SLEEP:-0}" = "1" ] || [ "${DRY_SLEEP:-0}" = "1" ] || [ "${EXTERNAL_WAIT:-0}" = "1" ]; then
  # Traps BEFORE register so no catchable-signal window exists where a
  # registered row outlives the process. Deregistering an unregistered id
  # is a harmless no-op ("not found").
  trap _qs_deregister EXIT
  trap 'exit 143' TERM
  trap 'exit 130' INT
  trap 'exit 129' HUP
  # Each sanctioned flag registers under its own id/type for ledger
  # observability; precedence QUIESCENCE > DRY > EXTERNAL_WAIT if more than
  # one is set (they are mutually exclusive by construction).
  if [ "${QUIESCENCE_SLEEP:-0}" = "1" ]; then
    _QS_JOB_NAME="quiescence-sleep-$$"; _QS_JOB_TYPE="quiescence-sleep"
  elif [ "${DRY_SLEEP:-0}" = "1" ]; then
    _QS_JOB_NAME="dry-idle-sleep-$$"; _QS_JOB_TYPE="dry-idle-sleep"
  else
    _QS_JOB_NAME="external-wait-sleep-$$"; _QS_JOB_TYPE="external-wait-sleep"
  fi
  _QS_PID="$(cat "/proc/$$/winpid" 2>/dev/null || echo "$$")"
  if bash "$_QS_BGJOBS_SCRIPT" register \
        --id "$_QS_JOB_NAME" --type "$_QS_JOB_TYPE" --pid "$_QS_PID" \
        --completion-check "true" >/dev/null; then
    _QS_JOB_ID="$_QS_JOB_NAME"
    if [ "$_QS_JOB_TYPE" != "external-wait-sleep" ]; then
      _QS_WAKE=$(( SLEEP_START + SECONDS_TO_SLEEP ))
      echo "$$ $_QS_WAKE $_QS_JOB_ID" > "$_QS_ACTIVE_FILE"
      # One line naming the registered job and its wake time, for the output file
      # a backgrounded caller reads (loop-terminal-protocol.md §4.2).
      echo "idle-sleep REGISTERED: job $_QS_JOB_ID pid $_QS_PID seconds $SECONDS_TO_SLEEP wake_at $(_qs_iso "$_QS_WAKE")"
    fi
  fi
fi

# : an idle sleep's end names what the body is owed, in the words of the SELECTION line (a Mind that sleeps runs no
# battery). Silent without a body, or with nothing owed; _qs_deregister is a no-op for a sleep that registered nothing.
if [ "${QUIESCENCE_SLEEP:-0}" = "1" ] || [ "${DRY_SLEEP:-0}" = "1" ]; then
  # An end asked for by a stop says nothing: a stopping Mind has nothing to act on, and /stop must not wait for a body read.
  trap '_qs_deregister; [ -f "$STOP_FILE" ] || [ -f "$STOP_REQ_FILE" ] || python3 "${_QS_BGJOBS_SCRIPT%/*}/body_manners.py" owes 2>/dev/null || true' EXIT
fi

for (( i=0; i<SECONDS_TO_SLEEP; i++ )); do
  [ -f "$STOP_FILE" ] && exit 0
  [ -f "$STOP_REQ_FILE" ] && exit 0
  # Wake-on-signal: caller wants backoff broken early because external state
  # changed. handle_wake_signal consumes the file and decides exit 2 vs
  # continue based on the debounce window + signal class.
  # Class "blocker" — always exit 2 outside debounce window.
  [ -f "$BLOCKER_CLEARED_FILE" ] && handle_wake_signal "$BLOCKER_CLEARED_FILE" blocker
  [ -f "$PQ_RESOLVED_FILE" ]     && handle_wake_signal "$PQ_RESOLVED_FILE"     blocker
  [ -f "$EMAIL_RECEIVED_FILE" ]  && handle_wake_signal "$EMAIL_RECEIVED_FILE"  blocker
  # perception-received (): an environment CHANGE reached the vessel.
  # BLOCKER, not informational — the informational demotion exists because
  # partner activity does not change a structurally user-gated quiescence, and
  # a change to the resident's OWN WORLD is the opposite of that.
  [ -f "$PERCEPTION_RECEIVED_FILE" ] && handle_wake_signal "$PERCEPTION_RECEIVED_FILE" blocker
  # member-line wake (, ): a member's line waits in the
  # workspace say inbox. BLOCKER class — a person spoke. NOT consumed (the
  # harness owns exactly-once delivery of .say via read_say, and a delete here
  # would lose the line).
  #
  # : the stale guard that previously required mtime >= STALE_BEFORE
  # is REMOVED. Its premise ("a .say that predates this call's start was
  # already delivered") is FALSE on a vessel: the vessel CLI's read_say DELETES
  # the .say on delivery, so a .say that still exists is UNDELIVERED. The vessel
  # holds a .say while a plan step is in flight (ADR-0052, at most 3 boundaries
  # or 120 s from first hold); on the D8 attempt-1 run that hold was 215.8 s.
  #
  # No bound is applied here (). The vessel reads the inbox at every
  # iteration boundary of its main loop, and each wake returns a tool result,
  # which is a boundary: a held line is delivered within a few calls, so the
  # vessel's hold above is the only bound.
  if [ -f "$SAY_FILE" ]; then
    date +%s > "$WAKE_DEBOUNCE_FILE"
    echo "WAKE_SOURCE say"
    exit 2
  fi
  # urgent-event wake (): like .say, no stale rule and not consumed (URGENT_FILE above), with two
  # differences. It ends the wait at the second look, a second after the first: an event that comes DURING the
  # wait raises perception-received a moment after it is queued, and the poll above ends the wait by that. Ended
  # here in between, the wait left the signal behind, and it ended the one loop's next rest with nothing new.
  # And only a queue that can be read: one the harness cannot read is never handed over, and would end every wait.
  if [ -f "$URGENT_FILE" ] && [ -r "$URGENT_FILE" ]; then
    if [ "$URGENT_SEEN" = "1" ]; then
      date +%s > "$WAKE_DEBOUNCE_FILE"
      echo "WAKE_SOURCE observation-urgent"
      exit 2
    fi
    URGENT_SEEN=1
  else
    URGENT_SEEN=0
  fi
  # Class "informational" — partner activity, demoted during quiescence.
  [ -f "$BOARD_ACTIVITY_FILE" ]  && handle_wake_signal "$BOARD_ACTIVITY_FILE"  informational
  [ -f "$CLAIM_RELEASED_FILE" ]  && handle_wake_signal "$CLAIM_RELEASED_FILE"  informational
  # Periodic heartbeat tick during long waits. Without this the heartbeat
  # mtime can cross runner_heartbeat.stale_minutes (default 30) during a
  # B7 cap sleep (1800s), letting recovery-gate.sh Condition 2 fire on the
  # next SessionStart. Tick every 60s. `|| true` so a heartbeat failure
  # never breaks the sleep, but stderr is intentionally NOT suppressed —
  # real errors must surface (see rb-400, heartbeat-tick.sh header).
  if (( i > 0 && i % 60 == 0 )); then
    bash "$HEARTBEAT_TICK_SCRIPT" >/dev/null || true
  fi
  sleep 1
done
