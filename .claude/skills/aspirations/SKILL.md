---
name: aspirations
description: "Runs the autonomous aspiration loop — the perpetual heartbeat that selects, executes, verifies, reflects on, and evolves goals forever. This is the core orchestrator for autonomous mode. Use whenever /boot finishes in autonomous mode, when re-entering the loop after autocompact recovery, or when the user runs /aspirations {sub-command} (status, next, loop, evolve, complete, add). Must NEVER be invoked from reader or assistant mode — loop restrictions enforce this."
user-invocable: false
triggers:
  - "/aspirations"
sub_commands:
  - status
  - next
  - loop
  - evolve
  - "complete <goal-id>"
  - "add <title>"
execution_history:
  total_invocations: 0
  outcome_tracking:
    successful: 0
    unsuccessful: 0
    success_rate: 0.0
  last_invocation: null
  known_pitfalls: []
  reconsolidation_trigger: "After 10 invocations with declining success rate, trigger skill review"
conventions: [aspirations, pipeline, goal-schemas, session-state, handoff-working-memory, infrastructure, reasoning-guardrails, experience, goal-selection, coordination]
minimum_mode: autonomous
revision_id: "skill-bootstrap-aspirations-cb577a"
previous_revision_id: null
---

# /aspirations — Perpetual Goal Loop Engine (Slim Orchestrator)

The heartbeat of the continual learning agent. Delegates ALL phase work to sub-skills
that load on-demand and fall out of context at compaction. The orchestrator stays as thin
as possible — phase bodies belong in sub-skills, not here — to minimize re-entry cost after
autocompact. (Further idle-path cost savings live in `core/scripts/idle-tick.sh`, which
short-circuits the turn before this file is even loaded when `blocked_sleep_until` is set.)

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter.

**Step 0.5: Sub-Command Dispatch** — Only the `loop` sub-command runs the
perpetual body below. For any other sub-command (`status`, `next`, `evolve`,
`complete`, `add`), the body below is cold weight. Gate it:

```
IF args is set AND args != 'loop':
    Read core/config/aspirations-subcommands-digest.md
    Follow the section matching <args>. RETURN.
# ELSE: args == 'loop' or unset → continue to the perpetual body.
```

<!-- DO NOT inline sub-command bodies back into this SKILL.md. The dispatch
     above diverts ~800 tokens worth of sub-command pseudocode off the hot
     path for every `/aspirations status|next|evolve|complete|add` invocation,
     and they never need the perpetual body. Keep them in the digest. -->


## Core Principle: No Terminal State

The system ALWAYS has work to do. If it doesn't, it creates work.
Completion of one thing seeds the next thing.

The loop never exits, but the loop's *work* may be observation rather than
generation. When the queue is structurally user-gated (every blocked goal
carries a valid `blocker_ref`), the quiescence gate
(`core/scripts/quiescence-gate.py`) may approve a longer sleep instead of
forcing B3/B4/B5 work generation every all-blocked cycle. See
`core/config/modes/autonomous.md` → "Core Design Principle: No Terminal State"
for the full doctrine and `core/config/conventions/goal-schemas.md` →
"Blocker Reference Schema" for the structural requirement that prevents
narrative-laundering into quiescence.

## Aspiration Update Notification (MANDATORY)

Whenever goals are added to an existing aspiration, notify the user with a summary.
If unable to reach user, create a `participants: [agent, user]` goal. Do NOT block.

## Autonomous Solution Attempt Protocol (ASAP)

Before filing ANY owner question (`pending-questions-add.sh`):
1. Search knowledge tree, reasoning bank, guardrails, experience archive
1a. **Check the standing-grant table FIRST** — `world/conventions/capability-routing.md`
    (`grant-NNN` rows + the Matching rule under them). A pending question asks the
    user to do something; a standing grant is the record that they already delegated
    it. This store is authoritative and cheap to read, and the four stores in step 1
    do NOT include it. `bash core/scripts/world-cat.sh conventions/capability-routing.md`
1b. If step 1a finds nothing, look for a grant not yet in the table:
    `bash core/scripts/board-read.sh --channel decisions --since 720h`, the same read of
    `--channel coordination` with `--tag` owner-directive, user-directive, owner-go, and a
    grep of `.claude/rules/` for a dated user grant (filter for permission language).
    A hit means the table is stale — materialize it into
    `capability-routing.md` this same iteration, so the next agent finds it at 1a.
2. If found: ATTEMPT it. If succeeds: skip pq-XXX
3. If fails: file pq-XXX with the attempts and `autonomous_search_done: true` in `--context`

Sibling gate at report time: `guard-1066` (re-verify a pending item's premise before presenting it to the user).
Rationale (WHY 1a precedes 1b; why a standing grant is not a capability, g-115-3636): core/config/rationale/aspirations-orchestrator-phase-notes.md § Autonomous Solution Attempt Protocol

## `loop` — The Perpetual Heartbeat

Select and execute goals continuously until explicitly stopped:

```
Bash: aspirations-read.sh --meta → get session_count
Bash: load-aspirations-compact.sh → IF path returned: Read it

# Phase -1.5: Agent State Gate Check (MANDATORY — call ALONE, do NOT batch)
# ════════════════════════════════════════════════════════════════════════════
# CRITICAL: Run THIS Bash call alone in its own message. Do NOT batch with
# Phase -1.4 (stop-requested check) or Phase -0.5 (loop-active set, heartbeat
# tick) into one Bash invocation: batching returns the gate result AFTER the
# signals are on disk (state=IDLE + loop-active=set + heartbeat=fresh, the
# `heartbeat_without_running` desync in `core/config/session-manifest.yaml`),
# so observers mis-classify an agent recovered to IDLE as alive.
# Rationale (WHY the gate result must return before any signal is written; the 2026-05-13 incident): core/config/rationale/aspirations-orchestrator-phase-notes.md § Phase -1.5
# ════════════════════════════════════════════════════════════════════════════
Bash: `session-state-get.sh`
state = stdout (trimmed)
IF state != "RUNNING":
    # Recovery occurred during the pause, OR /stop completed, OR an observer
    # session somehow reached the loop body. Either way: STOP — no signal
    # writes, no heartbeat tick.
    IF agents/<agent>/session/recovery-notice EXISTS:
        Read agents/<agent>/session/recovery-notice → capture the recovery cause
    # Terminal tool call (guard-454): the orchestrator's abort MUST end on
    # a tool call, not prose. A Bash echo surfaces the diagnostic AND
    # satisfies return-protocol; the iteration ends because no follow-up
    # Skill(aspirations) is emitted.
    Bash: `echo "Loop will NOT start — agent-state=<state>. Auto-recovery likely fired while session was paused. [Include recovery-notice cause if read above.] Run /start <agent-name> --mode autonomous from a fresh terminal to resume."`
    RETURN  # No further tool calls — loop death here is intentional.

# Phase -1.45: Runner-Identity Gate (multi-runner ejection, 2026-05-23)
# ════════════════════════════════════════════════════════════════════════════
# The state check above answers "is this AGENT running?", NOT "am I THE runner?": a second
# terminal on the same agent passes it forever. runner-identity-check.sh compares this session's
# $MIND_SID (injected into every Bash call by bash-agent-inject.py) against the loop's
# recorded runner SID:
#   exit 0 = I am the runner, OR ambiguous (fail-open) → CONTINUE
#   exit 1 = definite non-runner mismatch              → EJECT
# Exit 1 ONLY on a definite mismatch (both SIDs known and different); any ambiguity continues.
# This is the FIRST and ONLY runner-identity checkpoint needed: the loop re-enters through this
# phase every iteration, so DO NOT scatter additional per-session checks mid-loop.
# Rationale (WHY the gate exists, why it self-heals and fails open): core/config/rationale/aspirations-orchestrator-phase-notes.md § Phase -1.45
# ════════════════════════════════════════════════════════════════════════════
Bash: `bash core/scripts/runner-identity-check.sh`
IF exit code == 1:
    # This session is NOT the runner. The script printed an actionable
    # diagnostic (which SID owns the loop, what to run instead) to stderr.
    # That Bash call IS the terminal tool call (return-protocol satisfied):
    # do NOT emit Skill(aspirations). Loop ejection here is intentional and
    # self-healing — the live runner is unaffected and keeps iterating.
    RETURN  # No further tool calls — non-runner exits the loop.

# Phase -1.4: Graceful Stop Handler (delegated)
# CRITICAL INVARIANT — do NOT re-add budget/context self-stop triggers here.
# The loop NEVER self-stops. Only /stop (user command) may set stop-requested, and it
# writes stop-target-mode FIRST (aspirations-graceful-stop D7 reads it): any other caller
# that sets stop-requested without it crashes D7 by design (fail loud, don't mask).
# Context pressure is soft degradation in OTHER phases; see core/config/stop-skip-conditions.md
# ("Context filling up — autocompact handles it" is a NON-stop-condition).
# Rationale (WHY no budget trigger; where context pressure is handled instead): core/config/rationale/aspirations-orchestrator-phase-notes.md § Phase -1.4
Bash: `session-signal-exists.sh stop-requested`
stop_signal = (exit 0)
IF stop_signal:
    Skill(aspirations-graceful-stop)
    RETURN  # Sub-skill completes the stop (D1-D7); DO NOT continue the iteration loop.
            # On next turn the agent is IDLE and the Session Start Protocol handles re-entry.

# Phase -1.35: Directive-Hold Pin (g-306-386)
# `stop-requested` survives turn boundaries; a USER DIRECTIVE does not — measured
# twice with a human waiting LIVE. Same survival pattern, OPPOSITE polarity. Placed
# after -1.4 so a real /stop still wins. Fail-open (rc=1) by contract.
# Rationale + coach field trace: core/config/rationale/directive-hold-pin.md
Bash: `bash core/scripts/interrupt-task.sh check`
IF exit code == 0:   # pinned — the command printed the task and the imperative
    Complete the task, then `interrupt-task.sh release --reason "<what happened>"`;
    or if genuinely blocked, say so TO THE USER and release with that reason.
    Do NOT proceed to Phase -1 / precheck / selection with the pin open.

# Phase -1: Initialize Working Memory (runs once, idempotent)
Bash: wm-read.sh --json
if all slots null:
    Read core/config/memory-pipeline.yaml
    Bash: wm-init.sh
    # session_start is a TOP-LEVEL WM slot — the slot session_artifacts_count.py reads for
    # the productivity-gate encoding_ratio — NOT active_context (whose canonical schema is
    # {summary, experience_refs, retrieval_manifest}; writing session metadata there both
    # targets a slot the gate never reads AND clobbers active_context's real schema). /start
    # is the canonical seeder (start/SKILL.md) and wm-reset preserves session_start, so seed
    # here ONLY as a fresh-WM fallback and ONLY when unset, to avoid overwriting the /start
    # run-start stamp with a mid-run timestamp. (g-115-2828 — the claimed "unset session_start
    # silently degrades encoding_ratio" did not reproduce: the unset case is loudly handled by
    # g-115-2179/guard-1090; the real bug was this misplaced write.)
    Bash: wm-read.sh session_start → IF the value is null: `date +%Y-%m-%dT%H:%M:%S | wm-set.sh session_start`
    Seed recent_violations, pending_resolutions from scripts
    IF handoff.yaml has known_blockers_active: seed known_blockers

# Phase -0.5: Session Marker + Loop State Restoration
Bash: `session-signal-set.sh loop-active`
# Per-iteration heartbeat tick — single call advances BOTH the local
# runner-heartbeat file mtime AND the cross-agent team-state.last_active
# field together. SSOT lives in the script, not here: future heartbeat
# additions (new fields, new endpoints) edit core/scripts/heartbeat-tick.sh
# and apply in-flight to every running agent on its next iteration —
# changes here would not take effect until autocompact reloads SKILL.md
# or the user runs /start --recover. See script header for the staleness
# threshold and the audit-existing-writers rationale (rb-399).
Bash: `bash core/scripts/heartbeat-tick.sh`

# Restore loop state from WM (persists across self-reinvocations and compaction)
Bash: wm-read.sh loop_state --json
IF loop_state is not null (not "null" string, not empty):
    # Continuing from previous iteration — restore counters
    goals_completed_this_session = loop_state.goals_completed
    productive_goals_this_session = loop_state.productive_goals
    evolutions_this_session = loop_state.evolutions
    last_evolution_goal_count = loop_state.last_evolution_at
    goals_since_last_alignment_check = loop_state.alignment_check_at
    aspirations_touched_this_session = set(loop_state.touched)
    session_signals = loop_state.signals
ELSE:
    # First iteration of session — initialize + increment session_count
    # IMPORTANT: session_count increments HERE (not above) because LOOP_CONTINUE
    # re-invokes this skill every iteration. Only the first iteration should count.
    Bash: aspirations-meta-update.sh --source world session_count <N+1>
    goals_completed_this_session = 0
    productive_goals_this_session = 0
    evolutions_this_session = 0
    last_evolution_goal_count = 0
    goals_since_last_alignment_check = 0
    aspirations_touched_this_session = set()
    session_signals = {
        routine_streak_global: 0,
        productive_streak: 0,
        routine_count_total: 0,            # total routine outcomes this session (never resets mid-session)
        goals_since_last_tree_update: 0,   # encoding drift counter (all outcome types)
        consecutive_goal_failures: 0,      # circuit breaker counter (same goal failing repeatedly)
        last_failed_goal_id: null,          # tracks which goal is looping
        consecutive_blocked_sleeps: 0,     # exponential backoff counter for blocked-idle sleep
        productivity_cooldown_streak: 0    # cool-down ladder level (Fix E — productivity-stop-gate.sh)
    }

# Phase -0.5a0: Orchestrator Entry Battery (g-115-2550 — ONE call replaces the
# per-phase presence checks of -0.5a / -0.5c / -0.5c.2 / -0.5e Branch B)
# Consumer action of CONFIRMED hypothesis 2026-07-16_sentinel-battery-survives-
# compaction: the precheck battery (g-115-2303) provably killed the omission
# class for precheck sentinels, but THIS entry sequence stayed LLM-enumerated —
# fresh miss 2026-07-18T00:07: a post-compaction re-entry ran the precheck
# battery correctly yet skipped Phase -0.5c (compact-checkpoint.yaml sat
# unconsumed 25min). Post-autocompact, "run the entry battery" is the only line
# that must survive summarization; the output re-derives the full entry
# protocol (actionable dispatches + the always-run footer in protocol order).
Bash: `bash core/scripts/orchestrator-entry-battery.sh`
IF output says "entry checks clean — no dispatches":
    The presence-gated phases below (-0.5a, -0.5c, -0.5c.2, -0.5e Branch B)
    have nothing to do — SKIP their preamble checks. STILL run the always-run
    calls the footer lists, each ONCE, at its own phase (-0.5c.1 stranded
    sweep, -0.5e.0/.0b/.0c checks, -0.5e idle-tick, -0.5e' verify-wake,
    -0.5d identity restore).
FOR EACH "▸ ENTRY: <name> (phase <phase>) payload=<json> → dispatch: <section>" line:
    Handle it via the NAMED phase section below. The payload is on the line —
    do NOT re-run wm-read for pending_phase_6_spark / blocked_sleep_until (the
    battery read IS the read; wm-read mutates accessed_at). The phase bodies
    keep ownership of action + clear (the battery is READ-ONLY).
IF output reports wrapper_failed or error=...:
    Fall back to the per-phase checks below unchanged. The battery must never
    block the loop.

# Phase -0.5a: Background Agent Result Collection
IF agents/<agent>/session/pending-agents.yaml EXISTS:  # battery: pending_agents line
    # list --json prunes stale agents (past timeout_minutes) before returning.
    # Stale agents are removed from the file and excluded from output.
    Bash: `pending-agents.sh list --json`
    FOR EACH non-stale agent: collect results, deregister. IF none pending: clear.

# Phase -0.5c: Compact Checkpoint Processing
# Full protocol: core/config/conventions/compact-recovery.md
IF agents/<agent>/session/compact-checkpoint.yaml EXISTS:  # battery: compact_checkpoint line
    # Step 1: Restore ALL WM slots from checkpoint (not just 4 — includes dynamic slots like loop_state)
    Bash: `compact-restore-slots.sh`
    # Step 2: Process encoding queue (precision-first — queue items contain precision_manifests)
    Process encoding queue (budget: min(5, queue_length)).
    # Step 3: One-shot consumption — handled by the script (g-115-962).
    # compact-restore-slots.py deletes the checkpoint at all clean success
    # paths (stale-skip, empty-checkpoint, restored-clean) and PRESERVES it
    # on the wm-uninitialized error exit for next-iteration retry. The
    # previous LLM-owned delete step silently dropped on the stale-skip
    # path; the script-side deletion closes that gap.

# Phase -0.5c.1: Stranded-Claim Sweep (g-115-1044)
# Autocompact between aspirations-claim.sh success and Phase 4 start can leave an in-progress
# claim with no execution-diary entry — the next iteration's selector sees the goal as "owned"
# and skips it, so it sits frozen until /felt-sense-checkin (75-goal cadence) catches it.
# Runs unconditionally — safe when no goals are claimed (exits 0 with {scanned: 0}). Its cost is
# O(THIS agent's outstanding claims): each foreign-sid claim past the 120m grace costs one REMOTE
# round trip, so a large `carrier_reads` in the output means this agent's claim backlog is the
# thing to fix, not the sweep.
# With --apply: releases the claim, flips status to pending, clears matching team-state.in_flight;
# a claim held by another LIVE instance of this agent (claimed_by_sid != this MIND_SID) is KEPT.
# The 5-min stale threshold guards against races where Phase 4 was just starting.
# SILENCE IS NEVER A CLEAN NO-OP HERE (g-115-6071): the script prints its whole result on every
# exit path, so a zero-byte result means the run did not finish — the wrapper below prints a loud
# line then (rc != 0 OR no output).
# INVOKE THE .sh WRAPPER, NEVER THE BARE .py (g-115-6188): only the wrapper sources _paths.sh; a bare
# `py -3` silently reads every shard from the LOCAL MIRROR, so the sweep could release a live claim
# or keep a dead one (guard-3864 / rb-7918).
# Rationale (WHY unconditional --apply stays correct, the 2026-08-13 cost measurements, why the diary is not box-local, the mirror-read measurement): core/config/rationale/aspirations-orchestrator-phase-notes.md § Phase -0.5c.1
Bash: `out=$(bash core/scripts/stranded-claim-sweep.sh --apply 2>&1); rc=$?; printf '%s\n' "$out"; { [ $rc -eq 0 ] && [ -n "$out" ]; } || echo "[stranded-claim-sweep] DID NOT COMPLETE (rc=$rc, bytes=${#out}) — it always prints on every exit path, so this is NOT scanned=0: stranded claims were NOT released this iteration. Re-run it alone before trusting any claim state, and check this agent's outstanding-claim count."`

# READING THE `possible-displacement` VERDICT (g-306-142) — IT IS A PROMPT TO
# CHECK, NEVER A CONCLUSION TO ACT ON. A record carrying
# `"verdict": "possible-displacement"` with `"ambiguous": true` (counted in
# `summary["possible_displacement"]`) means that claim's claimed_by_sid is not
# this session's WHILE the agent's diary shows activity for the goal. That fits
# BOTH "another instance of me won the claim merge and I was displaced" AND the
# ORDINARY case "a peer instance legitimately holds it and I never worked it" —
# and no box-local store separates them, because the diary is not box-local
# (session-manifest.yaml gives execution-diary.jsonl sync_tier: continuity, remote-authoritative).
# The ordinary case is the COMMON firing.
displacement_seen = any record in the sweep output with
                    verdict == "possible-displacement"
IF displacement_seen:
    Bash: `board-read.sh --channel coordination --since 24h`
    Look for a claim post on that goal_id from a DIFFERENT session_id — claim
    posts are append-only, so BOTH claims survive the merge overwrite that
    destroyed the evidence in the claim record itself (guard-1460).
    IF such a post exists AND its session is live:
        You were displaced. ABORT your work on that goal and do NOT re-select
        it this iteration. Do NOT release the claim — post-merge it belongs to
        the WINNER, and releasing would re-open the goal to a third instance,
        widening the conflict you just detected.
    ELSE:
        Ordinary peer-claim case. Continue the iteration unchanged.
# NEVER wire an automatic abort onto this verdict: under the ordinary reading
# it would abort a peer's legitimate work on every firing. The sweep stays
# report-only for the same reason — the consumer is this orchestrator, not the
# script. g-306-143 owns finding a sound per-session discriminator; only if
# that lands may this branch be strengthened.
# Rationale (WHY the verdict is hedged and why the diary cannot decide it):
#   core/config/rationale/possible-displacement-verdict.md

# Phase -0.5c.2: Pending Phase-6 Spark Sentinel (g-115-1174)
# Consumes the `pending_phase_6_spark` WM slot, written by recurring-close.sh (EARLY, before the
# four phases) and by iteration-close.sh do_state_update (non-recurring deep closes).
# PRESENCE IS NOT COMPLETION: test a close with achievedCount, never this slot (occ127).
# Both producers also emit a stdout imperative; spark-fire-dedup makes in-turn firing + sentinel
# consumption idempotent. Sentinel-lifecycle pattern (rb-428): wm-read → if non-null → action →
# clear via `echo null | verified-wm-set.sh`, which reads the slot back (g-115-3698). One-shot; all four clears below.
# Rationale (WHY two producers, and the history g-115-2416 / g-115-2848 / g-115-2839 / g-115-2404): core/config/rationale/aspirations-orchestrator-phase-notes.md § Phase -0.5c.2 producers
# Rationale (WHY the sentinel outlives a backgrounded close, why each clear is read back, why a deep sentinel is never cleared on its TTL): core/config/rationale/pending-phase-6-spark-consumer.md
signal = Phase -0.5a0 battery payload for pending_phase_6_spark
         (fallback only if battery errored: Bash: wm-read.sh pending_phase_6_spark --json)
IF signal is not null:
    expires_at = signal.get("expires_at")
    now_iso    = current ISO timestamp
    expired    = (expires_at is set AND now_iso > expires_at)
    # A deep sentinel is never cleared on its TTL alone (g-115-13639, guard-2620): expiry
    # is a clock event, not a measurement. set_at is written when the close STARTS, so a
    # close longer than 60 min outruns the TTL and is consumed expired (observed once: a
    # 62 min close, consumed 2 min late, spark still owed). The dedup check reads the
    # firing record, so it tells that slow close from a stale sentinel; it runs first.
    IF signal.outcome == "deep":
        # Dedup against the fast-stdout-path double-fire (g-115-1203): if THIS goal was sparked at/after
        # this sentinel's set_at (the window's LOWER bound is widened by MAX_BG_CLOSE_DURATION_MIN, so a
        # fire up to that long BEFORE set_at still counts), the in-turn spark already consumed it — SKIP
        # and just clear. Expect "skip" on a fire that predates set_at by minutes: designed, not an
        # inversion. "fire" = bg-timeout path (no in-turn fire happened). Fail-open: on any error the
        # check prints "fire", so a dedup bug never suppresses a spark.
        # Pipe the wm slot through the pure helper in ONE bash call (the helper must not spawn
        # `bash wm-*.sh` itself — rb-225/rb-247 hang). The flags below make the check CONSUMPTION-based:
        # --sentinel-set-at, --producer, --occurrence-start, --diary-file, --consumed-at.
        # Rationale (WHY each flag exists: g-115-1404, g-115-3351, g-115-9998, g-115-4201, g-115-13639): core/config/rationale/aspirations-orchestrator-phase-notes.md § Phase -0.5c.2 dedup flags
        Bash: dedup=$(bash core/scripts/wm-read.sh spark_fired_session --json | py -3 core/scripts/spark-fire-dedup.py check {signal.goal_id} --sentinel-set-at "{signal.set_at}" --producer "{signal.producer}" --occurrence-start "{signal.occurrence_started_at}" --diary-file "agents/$MIND_AGENT/session/execution-diary.jsonl" --consumed-at "$(date +%Y-%m-%dT%H:%M:%S)")
        IF dedup == "skip":
            Output: "▸ PENDING-PHASE-6-SPARK: dedup-skip for {signal.goal_id} — spark already fired in-turn (fast-stdout path) at/after this sentinel's set_at; clearing sentinel without re-firing (g-115-1203 / g-115-1404; expired={expired})"
            Bash: `echo 'null' | verified-wm-set.sh pending_phase_6_spark`
        ELSE:
            # "fire" — bg-timeout path: no in-turn fire, so the set_at
            # comparison finds no same-close fire. (The legacy "5-min window
            # elapsed" false-fire is fixed by the set_at basis — g-115-1404.)
            # Fire Phase 6 spark for the named recurring goal. The sentinel
            # carries goal_id + source + summary so the spark handler has the
            # context that the in-bg stdout would have provided.
            Output: "▸ PENDING-PHASE-6-SPARK: outcome=deep for {signal.goal_id} — firing Skill(aspirations-spark) before precheck (expired={expired})"
            invoke /aspirations-spark with: goal_id={signal.goal_id},
                                            source={signal.source},
                                            outcome_class=deep,
                                            summary={signal.summary}
            # Clear AFTER spark dispatch (one-shot).
            Bash: `echo 'null' | verified-wm-set.sh pending_phase_6_spark`
    ELIF expired:
        # A non-deep sentinel owes no spark, so its age only picks the log line.
        Output: "▸ PENDING-PHASE-6-SPARK: expired (set {expires_at}, age > 60min) — clearing without action"
        Bash: `echo 'null' | verified-wm-set.sh pending_phase_6_spark`
    ELSE:
        # outcome=routine — Phase 6 is skipped by the standard skip-rule.
        # Clear silently; the sentinel just records the close attempt.
        Output: "▸ PENDING-PHASE-6-SPARK: outcome=routine for {signal.goal_id} — Phase 6 skipped per skip-rule, clearing sentinel"
        Bash: `echo 'null' | verified-wm-set.sh pending_phase_6_spark`
    # Continue to Phase -0.5e.0.

# Phase -0.5e.0: Quiescence-Cycle Fast-Path Short-Circuit (g-303-12)
# Runs BEFORE idle-tick.sh. Re-validates the LAST gate-approved quiescence cycle (same blocker hash,
# nothing expired, no new work, no pending blocker signal, under the consecutive-short-circuit cap) and
# on a HIT re-sleeps directly WITHOUT loading the heavy skill chain. Every path fails open to a MISS
# (empty stdout), so a bug here can only fall back to the normal full cycle; the common path (not in
# quiescence) is ONE cheap script call returning empty.
# Rationale (WHY a fast path, what the script validates): core/config/rationale/aspirations-orchestrator-phase-notes.md § Phase -0.5e.0
Bash: py -3 core/scripts/quiescence-cycle-cache.py check
IF stdout contains "=== QUIESCENCE CACHE HIT ===":
    # The directive names the EXACT single tool call to emit: an
    # interruptible-sleep with run_in_background=true carrying the cached
    # sleep_seconds. Emit ONLY that Bash call as the terminal action and RETURN.
    # Do NOT run idle-tick.sh, do NOT load Skill(aspirations), do NOT run
    # precheck/selection/execution. The bg sleep IS the terminal tool call;
    # when the harness notifies you of its exit, re-enter via Skill(aspirations)
    # args='loop'. Do NOT ScheduleWakeup to poll the sleep — the harness
    # auto-notifies on bg completion (schedule-wakeup-correctness.md
    # Anti-pattern A). This mirrors idle-tick.sh Branch A's terminal contract.
    Emit the directive's single `Bash(... interruptible-sleep.sh {sleep_seconds}, run_in_background=true)` call. RETURN.
# ELSE: cache MISS (empty stdout) — fall through to the dry-idle cache check below.

# Phase -0.5e.0b: Dry-Idle-Cycle Fast-Path Short-Circuit (g-115-2084-d, Layer 4)
# Runs right AFTER the quiescence-cache check (mutually exclusive: _dry_idle.is_dry_state is False whenever
# quiescence approved) and BEFORE idle-tick.sh. In a persistent DRY trough (zero executable goals +
# quiescence denied/na) it re-validates the last dry-idle-tick decision and on a HIT re-sleeps the SAME
# dry-curve backoff directly WITHOUT loading the heavy skill chain; the emitted sleep is capped at
# earliest_wake_at (the next defer/recurring/blocker timer). Every path fails open to a MISS (empty
# stdout); the common path is ONE cheap script call.
# Rationale (WHY the dry cache honors the full curve up to 2h where the quiescence cache caps at 600s): core/config/rationale/aspirations-orchestrator-phase-notes.md § Phase -0.5e.0b
Bash: py -3 core/scripts/dry-idle-cycle-cache.py check
IF stdout contains "=== DRY-IDLE CACHE HIT ===":
    # Same terminal contract as the quiescence cache above: emit ONLY the
    # directive's single Bash(... DRY_SLEEP=1 ... interruptible-sleep.sh
    # {sleep_seconds}, run_in_background=true) call and RETURN. Do NOT run
    # idle-tick.sh, do NOT load Skill(aspirations), do NOT run precheck/
    # selection/execution. The bg sleep IS the terminal tool call; when the
    # harness notifies you of its exit, re-enter via Skill(aspirations)
    # args='loop'. Do NOT ScheduleWakeup to poll the sleep — the harness
    # auto-notifies on bg completion (schedule-wakeup-correctness.md
    # Anti-pattern A). guard-967/882: the DRY_SLEEP=1 bg sleep is the sanctioned
    # Tier-A registered-mechanism pacing — interruptible-sleep.sh registers it as
    # a background job (type dry-idle-sleep) so stop-hook Gate 2.6 ALLOWs the
    # turn-end. This mirrors the quiescence cache's terminal contract exactly.
    Emit the directive's single `Bash(... interruptible-sleep.sh {sleep_seconds}, run_in_background=true)` call. RETURN.
# ELSE: cache MISS (empty stdout) — fall through to the dry-spin guard below.

# Phase -0.5e.0c: Dry-Spin Guard — narrated-yield backstop (g-357-88)
# Every fast path above CONSUMES state the previous cycle must have WRITTEN, so a
# cycle that routed all_blocked and then narrated B6.5/B7/B7.2 without running
# them is invisible here and the loop reloads the ~75-min handler back to back
# (measured, coach 2026-09-03 02:10Z). This fires only on the script-written
# last_all_blocked marker plus three independent absences (no blocked_sleep_until,
# no registered sleep job, no diary row after the route). Fails open to a MISS.
# Rationale: core/config/rationale/dry-spin-guard.md
Bash: py -3 core/scripts/dry-spin-guard.py check
IF stdout contains "=== DRY-SPIN GUARD ===":
    # Same terminal contract as the two caches above: emit ONLY the directive's
    # single Bash(... DRY_SLEEP=1 ... interruptible-sleep.sh, run_in_background=true)
    # call and RETURN. Do NOT load the all-blocked handler, do NOT run selection.
    Emit the directive's single `Bash(... interruptible-sleep.sh {sleep_seconds}, run_in_background=true)` call. RETURN.
# ELSE: MISS (empty stdout) — fall through to idle-tick.sh below.

# Phase -0.5e: Blocked-Sleep Recovery — cheap-path sentinel + gated digest load.
# DO NOT inline the digest here. Loading it every iteration (vs. only when a
# directive fires or a timer is set) adds ~2k tokens to the hot path. The
# common path (no blocked timer, no idle-tick directive) exits this phase
# with only one cheap script call and zero digest load.
# DO NOT call idle-tick.sh or wm-read.sh blocked_sleep_until a second time
# inside the digest — idle-tick is time-dependent (recomputes REMAINING on
# every call) and wm-read.sh mutates accessed_at. The outputs from the two
# calls below MUST be the only ones the digest consumes.
Bash: core/scripts/idle-tick.sh
IF stdout contains "=== IDLE TICK ===":
    # Branch A — idle-tick directive. Digest names the exact sleep to run.
    Bash: core/scripts/load-blocked-sleep-recovery.sh → IF path returned: Read it
    Follow Branch A from the digest. RETURN.
ELSE:
    value = Phase -0.5a0 battery payload for blocked_sleep_until
            (fallback only if battery errored: Bash: wm-read.sh blocked_sleep_until)
    IF value is not "null" and not empty:
        # Branch B — post-sleep residual / checkpoint-wake / expired-timer.
        Bash: core/scripts/load-blocked-sleep-recovery.sh → IF path returned: Read it
        Follow Branch B from the digest inline.
    # ELSE: no timer set — fall through to Phase -0.5d (identity restoration).

# Phase -0.5e': Quiescence Wake-Verify (Change 2)
# On re-entry after any sleep, check whether quiescence was active and verify
# that external state drift matches the agent's actions. The gate reads its
# own active_snapshot from WM — calling when no snapshot exists is a no-op.
# rc=0 clean, rc=2 drift detected (gate logs audit record AND increments the
# misses counter; 3 consecutive misses auto-disable quiescence for session).
# Safe to call unconditionally; the script handles the no-snapshot path.
Bash: MIND_AGENT=<agent> py -3 core/scripts/quiescence-gate.py verify-wake
# Parse JSON stdout; on rc=2 (miss), file an Investigate goal naming the
# drifted external_id so the next iteration resolves the missed signal.

# Phase -0.5d: Identity Context Restoration
Read agents/<agent>/self.md
Bash: world-cat.sh program.md  # skip if empty/missing
```

## ═══ PER-ITERATION OBLIGATIONS (MANDATORY — never skip) ═══

After every goal execution, these MUST complete before `LOOP_CONTINUE`.
Each obligation is a `Bash: iteration-close.sh --phase <name>` call PLUS the
LLM-residue checklist from `core/config/iteration-close-digest.md`. The bash
handles the mechanical bookkeeping (status updates, streaks, journal, WM,
team-state, diary, board posts); the digest directs the LLM-only judgment steps.

Before the first VERIFY call in a session, load the residue digest:
`Bash: load-iteration-close-digest.sh → IF path returned: Read it`
(`context-reads.py check-file` dedups — cheap to call every iteration; only
the first firing per session actually reads the file into context.)

1. **VERIFY**: `Bash: iteration-close.sh --phase verify ...` + digest § VERIFY
   (Gate D §4.6 [omni bless amendment 2026-06-11]: when `bash core/scripts/gate-d-check.sh`
   returns "on", prefix the verify call — or the recurring-close.sh shortcut — with the
   primary-outcome env vars: `GATE_D_VERIFY_FIRST_PASS=<true|false>
   GATE_D_VERIFY_ESCALATION_DEPTH=<0-3> GATE_D_RETRY_COUNT=<n>`.
   first_pass = Phase 5 verify accepted on the FIRST attempt (no Q1→Q2 escalation,
   no re-execution). **A goal whose final status is `blocked` or `skipped` did NOT
   first-pass — set GATE_D_VERIFY_FIRST_PASS=false for it** (amendment 6: the first
   two pilot goals reported first_pass=true while ending blocked — a blocked goal
   cannot have passed verification; compute the value from what actually happened,
   never default it to true). These fields are arm-blind — never name or infer the
   arm. Without this prefix the OUTCOME record's primary endpoint is null and the
   goal is dropped at analysis join time.)
2. **STATE**: `Bash: iteration-close.sh --phase state-update ...` + digest § STATE-UPDATE
3. **MAINTAIN**: Working memory maintenance — sensory buffer, aging, prune (already bash)
4. **LEARN**: `Bash: iteration-close.sh --phase learning-gate ...` + digest § LEARNING-GATE
5. **PRODUCTIVITY**: `Bash: iteration-close.sh --phase productivity-check`

**Recurring-goal shortcut**: when the just-executed goal has `recurring: true`,
collapse steps 1, 2, 4, 5 into a single call:
`Bash: recurring-close.sh <goal-id> <routine|deep> --source <world|agent> [--summary "..."] [--tree-updated] [--tree-updated-override] [--artifacts-count N] [--encoding-score X] [--findings-count N]`

The five § STATE-UPDATE quality flags (g-115-3192) are forwarded to the wrapped
`--phase state-update` ONLY. Pass them on THIS call for a deep close — guard-1235
rules out any post-hoc amend, because re-running state-update to add them re-fires
journal-append and iteration-commit. Omitting them leaves iteration-close.sh at its
argparse defaults, exactly as before.
This wraps the 4 phases atomically AND advances `lastAchievedAt` (via
`aspirations-complete-by.sh` inside `iteration-close.sh do_verify`) AND
maintains the cross-session `consecutive_routine` counter on the goal AND
fires `cargo-cult-detector.py` at threshold (`recurring.cargo_cult_threshold`,
default 3 in `core/config/aspirations.yaml`) AND — Magic Wand #1, alpha
session-60 — applies signal-mutation Block A/B/C/D atomically via
`recurring-loop-state-mutate.sh` BEFORE the four iteration-close phases.
The bash gate is the single writer for `routine_streaks[goal.id]`,
`signals.routine_streak_global`, `signals.routine_count_total`,
`signals.productive_streak`, `signals.consecutive_blocked_sleeps` (deep
reset only), `goals_completed_this_session`, and
`productive_goals_this_session`. **The LLM MUST NOT also patch these
fields** — the previous manual workflow ("after recurring-close, bump
goals_completed and update routine_streaks manually") is retired and
double-counts streaks if reintroduced.

Without this shortcut, recurring goals re-select forever at high score
because `lastAchievedAt` never advances through the plain
`iteration-close.sh status completed` path. Step 3 (working memory
maintenance) still runs separately around the wrapper.

**Phase 6 spark is NOT wrapped by recurring-close.sh** (g-115-977 / g-115-965).
The shortcut collapses Phase 5/8/12 but Phase 6 (aspirations-spark) sits
between Phase 5 (verify) and Phase 8 (state-update) in the larger iteration
body and must be invoked separately for deep outcomes. recurring-close.sh
emits an OUTCOME-AWARE terminal imperative on stdout: when its final
classification (post Block A/C flip) is `deep`, the imperative directs
`Skill(aspirations-spark)` FIRST then `Skill(aspirations)` LOOP_CONTINUE;
when `routine`, only the LOOP_CONTINUE imperative fires. Follow the script's
terminal imperative verbatim — DO NOT skip Phase 6 on deep recurring closes,
and DO NOT fire it on routine closes. The previous (pre-g-115-977) imperative
unconditionally said "Skill(aspirations) only", which silently bypassed Phase 6
on forced-flip deep outcomes — the docs-vs-impl drift class flagged by the
universal reasoning-bank entry "Docs-vs-impl drift in framework shortcut
wrappers".

The sub-skills `aspirations-verify`, `aspirations-state-update`, and
`aspirations-learning-gate` remain on disk for `/boot`, consolidation, and
edge cases that need the full protocol — they are NOT a hot-path fallback.
The hot path is always `iteration-close.sh`; if it fails, fix the script.

Skip rules:
- Spark: SKIP if outcome_class == "routine"
- Completion review: SKIP if aspiration not fully complete
- Evolution: respects per-session cap (max_evolutions_per_session)

If ANY obligation is skipped without justification, log "OBLIGATION SKIPPED: {phase}".

## Loop Continuation Protocol (LOOP_CONTINUE)

Every `LOOP_CONTINUE` means a single step: call `Skill('aspirations') with args='loop'`.

LLM-side `wm-set loop_state` mirror retired (g-283-04/05/06 closed). Bash gates
are the sole writers of loop_state. The trio: `recurring-loop-state-mutate.py`
(routine_streaks, signals, *_this_session counters via recurring-close.sh),
`loop-state-bump-counters.py` (goals_completed / productive_goals via
iteration-close.sh do_state_update — fires for BOTH recurring and non-recurring
goals), and `iteration-close.sh` (top-level orchestrator that calls both).
Regression tests pin the contract: shape invariance via
`test_compact_restore_loop_state_shape.py` (g-283-03), counter advance via
`test_loop_state_counter_advance.py` (g-283-06).

This is NOT optional. The `Skill()` call is what keeps the loop alive.
NEVER produce text-only output at a `LOOP_CONTINUE` point.
NEVER skip the `Skill()` call. NEVER say "continuing..." without calling it.
NEVER substitute with inline code instead of the `Skill()` call.

```
# ═══ SINGLE ITERATION (self-reinvoking via LOOP_CONTINUE) ═══
# The per-iteration body (Phases 1.5, 3, 4, 4.5, 5, 5.3, 5.5, 5.7, 6, 7, 8, 8-stop, 8.0.5,
# 8.0.6, 8.1, 8.7, 8.8, 9, 10, 11, 12) lives in core/config/aspirations-loop-digest.md, the
# authoritative per-iteration spec (state variables, phase ordering + skip rules, the LOOP_CONTINUE
# contract: just Skill('aspirations'), no preceding wm-set): follow it inline. Edge cases
# (CREATE_BLOCKER structural JSON, Cognitive Primitives, rare fallbacks) live in the sub-skill
# SKILL.md files it names.
Bash: load-loop-digest.sh → IF path returned: Read it
# ═══ END SINGLE ITERATION ═══
```

## Single-Iteration Body — Where It Lives

- **Primary spec**: `core/config/aspirations-loop-digest.md` (loaded via
  `load-loop-digest.sh`). The digest IS the source of truth for the
  per-iteration body — no companion SKILL.md copy exists to drift against.
- **Full pseudocode**: Sub-skills own their own phase bodies
  (`aspirations-precheck`, `aspirations-select`, `aspirations-all-blocked`,
  `aspirations-execute`, `aspirations-verify`, `aspirations-spark`,
  `aspirations-state-update`, `aspirations-evolve`,
  `aspirations-learning-gate`, `aspirations-consolidate`, `aspirations-graceful-stop`).

<!-- The remainder of this SKILL.md is session-end consolidation and
     reference sections. The single-iteration body itself is NOT here — it
     lives in the digest above. Do not re-inline it: reload cost is the
     whole point of the extraction. -->

### Session-End Consolidation Pass

Run when the loop stops (Phase 10 BREAK). Hippocampal "sleep replay".

```
# Graduated consolidation: check encoding queues before loading full skill
Bash: consolidation-precheck.sh
# Returns JSON: {"verdict":"FAST"|"FULL", "total": N, ...}

IF verdict == "FULL" (total > 0):
    invoke /aspirations-consolidate with: session_count, goals_completed_this_session, evolutions_this_session
ELIF verdict == "FAST" (total == 0):
    # Load ~150-line housekeeping digest instead of full ~497-line skill
    Bash: load-consolidation-housekeeping.sh → IF path returned: Read it
    # Follow housekeeping steps. If encoding work appears mid-consolidation
    # (rare), invoke /aspirations-consolidate for the full pipeline.
ELSE:
    # Precheck error — safe fallback
    invoke /aspirations-consolidate with: session_count, goals_completed_this_session, evolutions_this_session

# Clear loop_state — clean slate for next session
echo 'null' | Bash: wm-set.sh loop_state
```

Consolidation MUST NOT call session-state-set.sh.
/stop invokes with stop_mode=true (skips tree rebalancing, reporting, user recap, restart).

### Auto-Session Continuation Protocol

**Within a session**: Stop hook (`.claude/settings.json`) blocks unconditionally when RUNNING.
No tiers, no counter, no safety valve. Just BLOCK + re-invoke `Skill('aspirations') with args='loop'`.

**Self-reinvocation**: Each iteration ends with LOOP_CONTINUE → saves state to WM → calls
`Skill('aspirations') with args='loop'`. The agent re-reads this SKILL.md fresh every iteration.
State persists via the `loop_state` WM slot.

**Across consolidation cycles**: Consolidation invokes `/boot` → detects handoff.yaml → continuation mode.

**Signal files**: `loop-active`, `stop-loop`, `handoff.yaml`

**Stopping**: /stop → IDLE + stop-loop → hook allows → loop exits. Ctrl+C also works.

---

## Reference Docs (loaded on-demand)

- **Completion check runners**: `Bash: load-completion-runners.sh` → `core/config/completion-check-runners.md`
- **Goal selection algorithm**: `core/config/goal-selection-algorithm.md`
- **Stop/skip conditions**: `Bash: load-stop-skip-conditions.sh` → `core/config/stop-skip-conditions.md`
- **Execute protocol**: `Bash: load-execute-protocol.sh` → `core/config/execute-protocol-digest.md`
- **Single-iteration loop body**: `Bash: load-loop-digest.sh` → `core/config/aspirations-loop-digest.md` (~112 lines — reloaded every LOOP_CONTINUE instead of the full body)
- **Output format**: `core/config/status-output.md`
- **State update protocol**: Defined in /aspirations-state-update

---

## Chaining Map

Hot-path phases (per iteration): `/aspirations-select`
→ `/aspirations-execute` → `/aspirations-verify` → `/aspirations-spark` (deep only)
→ `/aspirations-state-update` → `/aspirations-learning-gate`. Conditional:
`/aspirations-precheck` (if NEXT ACTION names it), `/aspirations-evolve` (cadence),
`/aspirations-complete-review` (near-complete), `/aspirations-strategic-scan`
(cadence), `/aspirations-all-blocked` (no goals). Session boundaries:
`/boot`, `/aspirations-consolidate`, `/aspirations-graceful-stop`. Full table
with call-site and return semantics: **`core/config/aspirations-chaining-map.md`**.

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
The orchestrator's terminal action is always LOOP_CONTINUE (Skill call) or a Bash
write (wm-set, session-signal-clear). Never end the loop with a text summary.

### Deadman's-switch terminal-pair (DEFAULT-ON since 2026-06-23)

The silent-loop-death gap — a turn ending on trailing text → no Stop event →
loop dies and sits dead for hours (observed 2026-06-21: 5 of 6 agents dead
1.5–4h) — is closed intrinsically by self-arming a resurrection wakeup. By
DEFAULT (Stage 5 onward — unless the per-agent opt-out flag
`agents/<agent>/session/deadman-disabled` is present), the iteration's terminal
response emits TWO batched tool calls in this EXACT order:

1. `ScheduleWakeup(prompt="<<autonomous-loop-dynamic>>", delaySeconds=600, noop=false, reason="deadman resurrection net")` —
   re-arm the deadman net. Single replace-slot (each iteration's re-arm
   replaces the prior); never fires on a healthy loop (the session is never
   idle 600s — the Skill chain re-arms it forward first); fires ONLY if a
   text-death leaves the session idle past 600s, resurrecting the loop via the
   sentinel.
2. `Skill(aspirations)` with `args='loop'` — the PRIMARY re-entry, the LAST
   call, continues the loop NOW exactly as before.

`Skill(aspirations)` is and stays the primary re-entry; the ScheduleWakeup is a
NET behind it, NOT a substitute (reconciles guard-511 / schedule-wakeup-
correctness.md Anti-pattern C). The `iteration-close.sh` / `recurring-close.sh`
imperatives print this pair by DEFAULT; they print `Skill(aspirations)` alone
(the pre-deadman status quo) ONLY when the `deadman-disabled` opt-out flag is
present. BOTH calls are mandatory EVERY iteration — emitting `Skill(aspirations)`
alone keeps THIS iteration alive but leaves the NEXT one unprotected (the net
covering iteration N+1 is the wakeup armed at iteration N's terminal). The arm is
always safe to emit: the deadman is purely additive and fail-safe — worst case
is a slow loop, never a dead one. Q5 (does Skill re-enter after the arm) RESOLVED
favorable over charlie's first 24h (23/23 re-entries, 0 deaths, ARMED-OK). Full
rationale + verified platform facts: `core/config/rationale/deadman-switch.md`.
