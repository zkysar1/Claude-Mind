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

<!-- DO NOT inline sub-command bodies back into this SKILL.md: they stay in the digest, off the hot path. -->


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

Before filing ANY owner question (`pending-questions-add.sh`, from any skill), Read
`core/config/orchestrator-branches/asap.md` and follow it: search, check the standing-grant
table (`capability-routing.md`) FIRST, attempt, and file only when the attempt fails.

## `loop` — The Perpetual Heartbeat

Select and execute goals continuously until explicitly stopped:

```
# Phase -1.5: Agent State Gate Check (MANDATORY — call ALONE, do NOT batch)
# One read-only call runs the four entry gates (-1.5 to -1.35) in order and stops at the
# first that fires. Never batch it with Phase -0.5's loop-active/heartbeat writes: the
# verdict must return before any signal is on disk (`heartbeat_without_running` desync).
# Each gate's WHY: the script's docstring and aspirations-orchestrator-phase-notes.md.
Bash: `bash core/scripts/loop-entry-gates.sh`   # last line: {"verdict": ...}; exit 0/10/11/12/13
IF verdict == not_running (exit 10):   # agent-state is not RUNNING: no signal writes, no tick
    # Terminal tool call (guard-454): end on a tool call, never prose; no Skill(aspirations).
    Bash: `echo "<the abort line the script printed, with its recovery notice>"`
    RETURN  # No further tool calls — loop death here is intentional.

# Phase -1.45: Runner-Identity Gate (multi-runner ejection, 2026-05-23)
IF verdict == not_runner (exit 11):   # definite SID mismatch; any ambiguity continued
    # The gate call printed which SID owns the loop and IS the terminal tool call:
    # do NOT emit Skill(aspirations). Self-healing; the live runner keeps iterating.
    RETURN  # No further tool calls — non-runner exits the loop.

# Phase -1.4: Graceful Stop Handler (delegated)
# CRITICAL INVARIANT — do NOT re-add budget/context self-stop triggers. The loop NEVER
# self-stops; only /stop sets stop-requested (core/config/stop-skip-conditions.md).
stop_signal = (verdict == graceful_stop)   # the gate ran `session-signal-exists.sh stop-requested`
IF stop_signal:
    Skill(aspirations-graceful-stop)
    RETURN  # Sub-skill completes the stop (D1-D7); DO NOT continue the iteration loop.

# Phase -1.35: Directive-Hold Pin (g-306-386)
# After -1.4, so a real /stop still wins. Rationale: core/config/rationale/directive-hold-pin.md
IF verdict == pinned (exit 13):   # the gate printed the pinned task and the imperative
    Complete the task, then `interrupt-task.sh release --reason "<what happened>"`;
    or if genuinely blocked, say so TO THE USER and release with that reason.
    Do NOT proceed to Phase -1 / precheck / selection with the pin open.

# Phase -1: Initialize Working Memory (runs once, idempotent)
Bash: wm-entry-check.sh   # one JSON line, not a WM dump
IF needs_init:
    Bash: wm-init.sh
    # session_start is a TOP-LEVEL WM slot (never active_context); /start seeds it, so seed here ONLY when unset (g-115-2828).
    Bash: wm-read.sh session_start → IF the value is null: `date +%Y-%m-%dT%H:%M:%S | wm-set.sh session_start`
    Seed recent_violations, pending_resolutions from scripts
    IF handoff.yaml has known_blockers_active: seed known_blockers

# Phase -0.5: Session Marker + Loop State Restoration
# One call sets loop-active, runs the per-iteration heartbeat tick (runner-heartbeat mtime AND
# team-state.last_active; SSOT core/scripts/heartbeat-tick.sh, rb-399), then restores loop state from WM.
Bash: bash core/scripts/loop-state-restore.sh --entry-marks   # one JSON object; bind each counter it prints, session_count too
# session_count null (session_count_error) or not in context: aspirations-read.sh --meta at session end; never 0.
IF first_iteration is false: the counters come from loop_state (continuing iteration).
ELSE (loop_state null, the session's first iteration):
    # The script ran `aspirations-meta-update.sh session_count <N+1>` here, ONLY on this
    # branch: LOOP_CONTINUE re-invokes this skill every iteration, and only the first counts.
    # It initialized productive_goals_this_session = 0, last_evolution_goal_count = 0,
    # goals_since_last_alignment_check = 0, aspirations_touched_this_session = set() and
    # session_signals (routine_streak_global, productive_streak, ..., last_failed_goal_id: null), all from
    # core/scripts/_loop_state_defaults.py. A bump_error says what to run by hand.

# Phase -0.5a0: Orchestrator Entry Battery (g-115-2550 — ONE call replaces the
# per-phase presence checks of -0.5a / -0.5c / -0.5c.2 / -0.5e Branch B)
# Post-autocompact, "run the entry battery" is the only line that must survive summarization.
Bash: `bash core/scripts/orchestrator-entry-battery.sh`
IF output says "entry checks clean — no dispatches":
    The presence-gated phases below (-0.5a, -0.5c, -0.5c.2, -0.5e Branch B)
    have nothing to do — SKIP their preamble checks. STILL run the always-run
    calls the footer lists, each ONCE, at its own phase (-0.5c.1 stranded
    sweep, -0.5e.0/.0b/.0c checks, -0.5e idle-tick, -0.5e' verify-wake,
    -0.5d identity restore).
FOR EACH "▸ ENTRY: <name> (phase <phase>) payload=<json> → dispatch: <section>" line:
    Handle it via the NAMED phase section below. The payload is on the line —
    do NOT re-run wm-read for pending_phase_6_spark / pending_close_owed / blocked_sleep_until (the
    battery read IS the read). The phase bodies
    keep ownership of action + clear (the battery is READ-ONLY).
IF output reports wrapper_failed or error=...:
    Fall back to the per-phase checks below unchanged. The battery must never
    block the loop.

# Phase -0.5a (pending-agents.yaml) and Phase -0.5c (compact-checkpoint.yaml): only on the battery's
# pending_agents / compact_checkpoint line, or when the battery errored and that file exists: Read
# core/config/orchestrator-branches/entry-file-dispatches.md § Phase -0.5a / § Phase -0.5c and follow it.
# Read failed: pending_agents → `pending-agents.sh list --json`, collect, deregister; compact_checkpoint →
# `compact-restore-slots.sh`, then the encoding queue (budget: min(5, queue_length); precision-first, precision_manifests).

# Phase -0.5c.1: Stranded-Claim Sweep (g-115-1044)
# Runs unconditionally (exits 0 with {scanned: 0} when nothing is claimed). With --apply: releases the claim,
# flips status to pending, clears matching team-state.in_flight; a claim held by another LIVE instance of
# this agent (claimed_by_sid != this MIND_SID) is KEPT. A large `carrier_reads` = this agent's claim backlog.
# SILENCE IS NEVER A CLEAN NO-OP HERE (g-115-6071): the .sh wrapper prints a loud DID NOT COMPLETE
# line when the sweep exits non-zero or prints nothing.
# INVOKE THE .sh WRAPPER, NEVER THE BARE .py (g-115-6188): only the wrapper sources _paths.sh; a bare
# `py -3` silently reads every shard from the LOCAL MIRROR, so the sweep could release a live claim
# or keep a dead one (guard-3864 / rb-7918).
# Rationale (WHY unconditional --apply stays correct, the 2026-08-13 cost measurements, why the diary is not box-local, the mirror-read measurement): core/config/rationale/aspirations-orchestrator-phase-notes.md § Phase -0.5c.1
Bash: bash core/scripts/stranded-claim-sweep.sh --apply

# `possible-displacement` (g-306-142): a sweep record with that verdict is a prompt to check, never a conclusion
# to act on. Do not abort, release or skip that goal on the verdict: first Read
# core/config/orchestrator-branches/possible-displacement.md and follow it. No such record: continue.

# Phase -0.5c.2: Pending Phase-6 Spark Sentinel (g-115-1174)
signal = Phase -0.5a0 battery payload for pending_phase_6_spark. The battery decides it (fire | skip |
clear-expired | clear-routine) and its dispatch text is the protocol: aspirations-spark on fire, then one clear.
decision unknown, or the battery errored: Read core/config/orchestrator-branches/pending-spark-by-hand.md.

# Phase -0.5c.3: Pending Close-Owed Sentinel (g-115-11905). No phase body: the battery's dispatch text IS the protocol.
signal = Phase -0.5a0 battery payload for pending_close_owed. decision unknown or battery errored: re-read the slot's dispatch text.

# Phase -0.5e.0: Entry idle chain. One call runs -0.5e.0 quiescence cache, Phase -0.5e.0b dry-idle
# cache, -0.5e.0c dry-spin guard, Phase -0.5e idle-tick.sh and -0.5e' verify-wake, in that
# order, and stops at the first directive, printed verbatim. Outcomes: core/scripts/entry-idle-chain.py. Why each phase:
# core/config/rationale/aspirations-orchestrator-phase-notes.md § Phase -0.5e.0 to § Phase -0.5e', and dry-spin-guard.md
value = Phase -0.5a0 battery payload for blocked_sleep_until  (battery errored: unknown)
Bash: MIND_AGENT=<agent> bash core/scripts/entry-idle-chain.sh  (add --hold-verify-wake IF value is set or unknown)
  # timeout 480000, alone in its message: a non-zero exit is an outcome. Moved to the background: wait, never re-run it.
By its last line, `entry-idle: <outcome>`:
  HIT: emit ONLY the directive's single `Bash(... interruptible-sleep.sh {sleep_seconds}, run_in_background=true)`
    call. RETURN. No Skill(aspirations), no ScheduleWakeup; its exit notice re-enters via Skill(aspirations) args='loop'.
  IDLE-TICK: Bash: core/scripts/load-blocked-sleep-recovery.sh → IF path returned: Read it. Follow Branch A. RETURN.
  HELD: IF value unknown: Bash: wm-read.sh blocked_sleep_until. IF value is set: load the digest as above and follow
    Branch B inline (never idle-tick.sh or wm-read.sh again inside it). Unless it RETURNed:
    Bash: MIND_AGENT=<agent> py -3 core/scripts/quiescence-gate.py verify-wake → rc=2 is DRIFT.
  DRIFT (verify-wake rc=2): file an Investigate goal naming the drifted external_id from its JSON.
  CLEAN, VERIFY-WAKE-ERROR: continue.
  No such line: the chain did not finish; run the five calls by hand, in the entry-battery footer's order.

# Phase -0.5d: Identity Context Restoration
Bash: core/scripts/load-identity.sh → Read each path returned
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
   (Gate D §4.6: when `bash core/scripts/gate-d-check.sh` returns "on", prefix the verify call — or the
   recurring-close.sh shortcut — with `GATE_D_VERIFY_FIRST_PASS=<true|false> GATE_D_VERIFY_ESCALATION_DEPTH=<0-3>
   GATE_D_RETRY_COUNT=<n>`. first_pass = Phase 5 verify accepted on the FIRST attempt; **a goal whose final status
   is `blocked` or `skipped` did NOT first-pass — set GATE_D_VERIFY_FIRST_PASS=false for it**. Never name or
   infer the arm. Without this prefix the goal is dropped at analysis join time.)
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
argparse defaults. The shortcut also advances `lastAchievedAt`, maintains the goal's `consecutive_routine`
counter, fires `cargo-cult-detector.py` at threshold and applies signal-mutation
Block A/B/C/D via `recurring-loop-state-mutate.sh` (recurring-close.sh's header
and the loop digest's single-writer table give each step). The bash gate is the single
writer for `routine_streaks[goal.id]`, `signals.routine_streak_global`,
`signals.routine_count_total`, `signals.productive_streak`,
`signals.consecutive_blocked_sleeps` (deep reset only),
`goals_completed_this_session`, and `productive_goals_this_session`. **The LLM
MUST NOT also patch these fields** (it double-counts streaks). Step 3 (working
memory maintenance) still runs separately around the wrapper.

**Phase 6 spark is NOT wrapped by recurring-close.sh** (g-115-977). Follow the
script's OUTCOME-AWARE terminal imperative verbatim: on its final classification
(post Block A/C flip) `deep`, `Skill(aspirations-spark)` FIRST then
`Skill(aspirations)` LOOP_CONTINUE; on `routine`, only LOOP_CONTINUE. DO NOT skip
Phase 6 on deep recurring closes, and DO NOT fire it on routine closes.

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

Bash gates are the sole writers of loop_state (`recurring-loop-state-mutate.py`, `loop-state-bump-counters.py`,
`iteration-close.sh`); the model writes no `wm-set loop_state` mirror (g-283-04/05/06).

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
    Precheck error, safe fallback: make the FULL call above

# Clear loop_state — clean slate for next session
echo 'null' | Bash: wm-set.sh loop_state
```

Consolidation MUST NOT call session-state-set.sh.
/stop invokes with stop_mode=true (skips tree rebalancing, reporting, user recap, restart).

---

## Reference Docs (loaded on-demand)

- **Completion check runners**: `Bash: load-completion-runners.sh` → `core/config/completion-check-runners.md`
- **Goal selection algorithm**: `core/config/goal-selection-algorithm.md`
- **Stop/skip conditions**: `Bash: load-stop-skip-conditions.sh` → `core/config/stop-skip-conditions.md`
- **Execute protocol**: `Bash: load-execute-protocol.sh` → `core/config/execute-protocol-digest.md`
- **Single-iteration loop body**: `Bash: load-loop-digest.sh` → `core/config/aspirations-loop-digest.md` (reloaded every LOOP_CONTINUE instead of the full body)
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

### Deadman's-switch terminal-pair

Unless the per-agent opt-out flag `agents/<agent>/session/deadman-disabled` is
present, the iteration's terminal response emits TWO batched tool calls in this
EXACT order:

1. `ScheduleWakeup(prompt="<<autonomous-loop-dynamic>>", delaySeconds=600, noop=false, reason="deadman resurrection net")` —
   re-arm the deadman net.
2. `Skill(aspirations)` with `args='loop'` — the PRIMARY re-entry, the LAST call.

`Skill(aspirations)` is and stays the primary re-entry; the ScheduleWakeup is a
NET behind it, NOT a substitute. The `iteration-close.sh` / `recurring-close.sh`
imperatives print this pair, and print `Skill(aspirations)` alone ONLY when the
`deadman-disabled` flag is present. BOTH calls are mandatory EVERY iteration —
emitting `Skill(aspirations)` alone keeps THIS iteration alive but leaves the
NEXT one unprotected (the net covering iteration N+1 is the wakeup armed at
iteration N's terminal). On a `<<autonomous-loop-dynamic>>` wakeup firing, or on
an autocompact resume that re-enters the loop body mid-iteration, that turn's
FIRST tool call MUST be the sentinel re-arm, BEFORE any loop-entry work that
could fail, THEN Phase -1.5 (`schedule-wakeup-correctness.md` § Re-arm FIRST).
Why, and the verified platform facts: `core/config/rationale/deadman-switch.md`.
