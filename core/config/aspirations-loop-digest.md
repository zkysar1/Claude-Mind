# Aspirations Loop — Single-Iteration Digest

Compact reference for the per-iteration body of `/aspirations loop`. Boot and
session-end sections stay in `.claude/skills/aspirations/SKILL.md`; the rest
of the iteration body is condensed here so LOOP_CONTINUE re-reads stay small.
For rare edge cases (full pseudocode, historical notes, fallback branches) read
the SKILL.md directly. The WHY, history and measurements that used to sit inline
in this digest are in `core/config/rationale/aspirations-loop-digest-phase-notes.md`.

## Iteration State Variables (persisted in `loop_state` WM slot by bash gates)

Seven counters plus `routine_streaks`. All MUST be re-loaded after autocompact.

```
goals_completed_this_session        (int)      — every close, bumped at state-update
productive_goals_this_session       (int)      — deep outcomes only
evolutions_this_session             (int)
last_evolution_goal_count           (int)
goals_since_last_alignment_check    (int)
aspirations_touched_this_session    (set[str])
session_signals                     (dict)     — see sub-keys below
routine_streaks                     (dict[goal_id → int])  — per-goal anti-drift
```

`session_signals` sub-keys: `routine_streak_global`, `productive_streak`,
`routine_count_total`, `goals_since_last_tree_update`,
`consecutive_goal_failures`, `last_failed_goal_id`,
`consecutive_blocked_sleeps`.

### Bash-owned fields (DO NOT include in LOOP_CONTINUE serialization)

These fields are written by bash gates DURING the iteration, NOT by the LLM at
LOOP_CONTINUE. The LLM serializing them clobbers bash mutations and re-introduces
the silent-corruption class Magic Wand #1 was designed to eliminate. Phase -0.5
of the next iteration restores loop_state from WM, picking up bash values.

Each streak/counter field has ONE writer PER PATH (a goal is either recurring
or not — the two writers never race on the same close). g-115-1785 closed the
last split-brain (a recurring-only writer + a non-recurring LLM-side instruction
that could never land because loop_state persistence is bash-owned).

| Field | Single writer (recurring / non-recurring) | Trigger |
|---|---|---|
| `signals.goals_since_last_tree_update` | `tree-encoding-drift-gate.py` (both paths) | iteration-close.sh state-update |
| `routine_streaks[goal.id]` | `recurring-loop-state-mutate.py` / `loop-state-bump-counters.py --recurring false` | recurring-close.sh (Block A) / iteration-close.sh state-update |
| `signals.routine_streak_global` | `recurring-loop-state-mutate.py` / `loop-state-bump-counters.py --recurring false` | recurring-close.sh (Block B/C) / iteration-close.sh state-update (Block B + ceiling-reset) |
| `signals.routine_count_total` | `recurring-loop-state-mutate.py` / `loop-state-bump-counters.py --recurring false` | recurring-close.sh (Block B) / iteration-close.sh state-update |
| `signals.productive_streak` | `recurring-loop-state-mutate.py` / `loop-state-bump-counters.py --recurring false` | recurring-close.sh (Block B) / iteration-close.sh state-update |
| `signals.consecutive_blocked_sleeps` | `recurring-loop-state-mutate.py` (deep reset) / `loop-state-bump-counters.py --recurring false` (deep reset) + LLM (Phase B7 backoff increment in all-blocked) | mixed |
| `goals_completed_this_session` | `recurring-loop-state-mutate.py` / `loop-state-bump-counters.py --recurring false` | recurring-close.sh + iteration-close.sh state-update |
| `productive_goals_this_session` | `recurring-loop-state-mutate.py` / `loop-state-bump-counters.py --recurring false` | recurring-close.sh + iteration-close.sh state-update |
| `touched` (aspirations_touched_this_session) | `loop-state-bump-counters.py --goal-id` | iteration-close.sh state-update — every close (g-115-1561) |
| `alignment_check_at` increment (goals_since_last_alignment_check) | `loop-state-bump-counters.py --goal-id` | iteration-close.sh state-update — every close (g-115-1561) |
| `alignment_check_at` reset to 0 | `loop-state-bump-counters.py --reset-alignment` | aspirations-select Self-Alignment Check fires (g-115-1561) |
| `evolutions` + `last_evolution_at` (evolutions_this_session, last_evolution_goal_count) | `loop-state-bump-counters.py --evolution-fired` | aspirations-evolve, every invocation (g-115-1561) |
| `signals.consecutive_goal_failures` + `last_failed_goal_id` | `goal-failure-counter.sh` (both paths) | Phase 5.3 record; 5.5 reset |

Signal mutation is FULLY bash-owned on BOTH paths (g-115-1785) — the LLM does
NOT apply Phase 4.1 Block A/B/C/D manually for either:
- **Recurring**: `recurring-close.sh` invokes `recurring-loop-state-mutate.sh`
  BEFORE the four iteration-close phases and uses the post-flip outcome (so the
  Block A/C routine→deep flip reaches verify/spark).
- **Non-recurring**: `iteration-close.sh` state-update passes `--recurring false`
  to `loop-state-bump-counters.py`, which applies Block A/B (streak counters) +
  Block C ceiling-RESET + Block D (`_this_session` counters) atomically under the
  same RMW as the goals_completed bump. The Block A/C outcome FLIP is omitted on
  this path (non-recurring goals are classified `deep` by default, so there is no
  routine→deep flip to make, and a state-update-time flip could not reach the
  already-run verify/spark anyway — see
  `core/config/rationale/signal-mutation.md` "Non-recurring path").

### LLM-owned fields (the only loop_state writes the LLM still makes)

One narrow, slot-specific read-merge-write remains — NOT a full-slot mirror:

- `idle_fallback_created` + `signals.consecutive_blocked_sleeps` — overlaid by
  aspirations-all-blocked (B2.5 idle_fallback / B7 backoff). Reached only on the
  all-blocked path.

g-115-1561 moved `evolutions` / `last_evolution_at` / `alignment_check_at` /
`touched` OUT of this set into bash ownership (table above); the LLM no longer
overlays them.

### Read-merge-write discipline for the remaining LLM-owned fields

Where an LLM-owned field above IS overlaid (learning-gate circuit-breaker pair;
all-blocked idle/backoff), the LLM MUST read loop_state fresh from WM, overlay
ONLY those specific keys onto the loaded dict, and write back. NEVER write
loop_state from a stale snapshot held since the start of the iteration — bash
gates have run since. NEVER overlay a bash-owned field (the table above) — that
re-introduces the clobber class g-115-1561 fixed.

## Phase Ordering (skip rules inline)

```
  # Tier 0 phase-cost telemetry: every Phase block wrapped by phase-start /
  # phase-end markers emits a greedy FIFO-paired duration record to
  # agents/<agent>/session/execution-diary.jsonl. phase-cost-report.py consumes these.
  # On early-return (LOOP_CONTINUE or RETURN) emit phase-end before returning;
  # unmatched starts show as `in_flight` in the report (detectable, not fatal).
  Phase 0-1.  Bash: bash core/scripts/iteration-open.sh --apply --phase-marker   # timeout 480000
              # g-115-6468. This is the amnesia-proof half: it writes the phase-start
              # marker and meter stamps, runs the entry checks + every tier-table lane, and
              # prints a per-stage rc table, FINDINGS ONLY, candidates, and its own
              # NEXT ACTION imperative — so a post-compaction resume re-derives the
              # entry from disk instead of from a summary. Run it BEFORE the Skill and
              # do NOT re-run what it already ran (the --apply lanes escalate twice).
              Skill(aspirations-precheck)   # only if NEXT ACTION names it
              Bash: execution-diary.sh phase-end phase-0-precheck
  Phase 1.5.  Strategic scan. Bash: strategic-scan-cadence-check.sh --all-triggers
              (read-only; decides goal_cadence, recurring_settling, time_cadence)
              rc 0 → Bash: execution-diary.sh phase-start phase-1-strategic-scan;
                   Skill(aspirations-strategic-scan), scan_trigger = its trigger=;
                   Bash: execution-diary.sh phase-end phase-1-strategic-scan.
              rc 1 with scan_due=false → no scan. Else the check failed: name it; no scan.
              The Skill alone writes last_strategic_scan (guard-155).
               # Rationale: core/config/rationale/aspirations-loop-digest-phase-notes.md § Phase 1.5
  Phase 2-2.9 Bash: execution-diary.sh phase-start phase-2-select
              Skill(aspirations-select) → goal | selection_reason | source
              IF selection_reason starts with "all_blocked":
                  Bash: execution-diary.sh phase-end phase-2-select
                  Skill(aspirations-all-blocked) → RETURN (yield turn)
                  # all-blocked sub-skill owns the B-ladder (quiescence gate B6.5 and its
                  # branches: aspirations-all-blocked/SKILL.md, Step B6.5; g-303-28)
              IF goal is None:
                  Bash: execution-diary.sh phase-end phase-2-select
                  # §4 idle ladder (B3 g-353-66): generation is the LAST rung.
                  Bash: precheck-eval.sh pipeline-depth --apply → IF candidate_tier=="on" AND groomable_count>0:
                      LOOP_CONTINUE if promoted, else ONE grooming bite (g-353-65) then LOOP_CONTINUE
                  /create-aspiration from-self --plan; fallback /research-topic + /reflect
                  # Dry-idle terminal (g-115-2084-c): if generation produced nothing
                  # executable, do NOT hot re-enter — the synchronous Skill re-entry
                  # beats the deadman 600s wakeup every cycle and IS the dry spin
                  # (g-115-2084). Re-check, then sleep on the Layer-2 curve.
                  Bash: goal-selector.sh   # re-check post-generation
                  IF selector returns all_blocked: LOOP_CONTINUE   # route to the
                      # B-ladder next iteration — B6.5 quiescence must get first
                      # refusal on a blocked (non-empty) queue; dry is only for
                      # the EMPTY queue (na = gate cannot run without blockers).
                  IF selector still returns an empty candidate list:
                      Bash: tick=$(py -3 core/scripts/dry-idle-tick.py --executable-count 0 --quiescence-decision na)
                      IF tick.dry == true:
                          Bash: idle-yield.sh --seconds {tick.sleep_seconds} --mode dry --label dry-idle --set-wake
                          Bash: DRY_SLEEP=1 bash core/scripts/interruptible-sleep.sh {tick.sleep_seconds} (run_in_background=true)
                          RETURN   # yield contract (guard-153): the registered bg sleep
                                   # (guard-967 Tier-A) IS the terminal; harness re-invokes
                                   # on completion/wake. No ScheduleWakeup, no Skill.
                  LOOP_CONTINUE   # new work exists (or tick fail-open) — normal re-entry
              Bash: execution-diary.sh phase-end phase-2-select --goal {goal.id}
  Phase 3.    IF compound: /decompose goal.id; if status==decomposed → LOOP_CONTINUE
  Phase 4.    Claim-conflict gate (live partner snapshot — see coordination.md
              "in_flight Field"):
               # Pass {source} AS WRITTEN: world, agent or cross-agent:<owner> (g-115-5570).
               # pre runs the partner in_flight check first (BOTH surfaces, g-306-276), then the
               # probe (g-305-03). partner_check_error, or no JSON, holds nothing back: say so.
               # Rationale (WHY short): core/config/rationale/aspirations-loop-digest-phase-notes.md § Phase 4
              Bash: goal-claim-start.sh pre --goal-id {goal.id} --source {source}
              verdict partner_held ({holder} in_flight on {surface}) or yield_board_claim (a
              board_partner_activity claim on another box) → do NOT claim or write team-state,
              journal the abort ("claim-conflict: {goal.id}, <holder or claim author>") and
              LOOP_CONTINUE.   # no phase-end
              verdict review_overlap → read the overlapping commits / board completion: shipped
              → mark it completed (superseded) via aspirations-update-goal.sh, journal it,
              LOOP_CONTINUE; still open → claim (the probe is ADVISORY, fail-open).
              Read its shipped_verdict / shipped_obliges too.
               # THE `IF source==world` GUARD IS GONE (g-306-249). Claim on BOTH sources: the
               # endpoint (`&source=agent`, g-306-238) and the release wrapper were each
               # MEASURED live before the guard was dropped (guard-2374: measure both layers).
               # Rationale (WHY the guard went, with both measurements): core/config/rationale/aspirations-loop-digest-phase-notes.md § the IF source==world guard
              aspirations-claim.sh --source {source} --start — its OWN Bash call, output
              VISIBLE (NEVER `>/dev/null 2>&1`, never newline-batched with the
              phase-4 markers below: g-115-2345 — a silenced 409 let echo execute
              zeta's claimed goal for a full phase; guard-1007).
               # `--source` IS NOT OPTIONAL NOW: without it the wrapper omits the query param, the
               # endpoint's "world" default applies, and an agent-queue goal 404s in the WORLD
               # queue.
              On that SAME
              claim call, forward the Scorer Sovereignty deviation code from
              select Phase 2.94 as a `--deviation "{deviation_code}"` argument
              (deviation_code is "" on the happy path — claiming the scorer top —
              which the gate treats as no-code and allows). IF the claim exits 2
              WITH a `scorer-sovereignty:` stderr message (the scorer-verdict gate
              refused an unsanctioned divergence, g-115-2812): journal the abort
              ("scorer-sovereignty refusal: {goal.id} not scorer top, no valid
              deviation") + LOOP_CONTINUE — re-select next iteration (the fix is
              either a valid --deviation code from Phase 2.94 or tuning
              meta/goal-selection-strategy.yaml, NOT routing around the gate).
              Parse the JSON:
              any `error` field OR claimed_by != self → journal abort +
              LOOP_CONTINUE (no phase-end — phase-start not yet written).
              Bash: goal-claim-start.sh post --goal-id {goal.id} --title "{goal.title}" --agent <self> [--need-record]
               # writes phase-start phase-4-execute AFTER the claim (g-115-1371 / rb-1533: the
               # marker must post-date claimed_at; pinned by test_stranded_claim_sweep.py), then
               # the team-state in_flight row (kept though redundant, g-115-3199). --need-record
               # only when the claim reply lacks `verification`/`description`: it returns both from
               # the per-goal query instead of the ~127 KB queue read (g-115-4323).
              # `started` and `status in-progress` are NOT written here — the claim
              # above owns both (`--start`, g-374-495: one store rewrite, not two;
              # `started` is a daemon setdefault, g-115-2175/g-115-2187-t, and an LLM
              # `started today` write would clobber the precise claim-time stamp).
              Bash: load-execute-protocol.sh → Read; follow inline.
              IF infrastructure_failure: aspirations-release.sh --source {source};
              team-state-clear-in-flight.sh --agent <self>;
              Bash: phase-close.sh --phase phase-4-execute --goal {goal.id}; LOOP_CONTINUE.
              Bash: phase-close.sh --phase phase-4-execute --goal {goal.id} --checkpoint execute
  Phase 4.1.  SIGNAL MUTATION (anti-drift) — FULLY BASH-OWNED on BOTH paths
              (g-115-1785). The LLM does NOT apply this manually anymore; the
              Block A/B/C/D pseudocode below is REFERENCE for what the two bash
              writers do. Persisting these fields from the LLM would violate the
              LOOP_CONTINUE contract (no loop_state mirror) and double-count.
               # RECURRING and NON-RECURRING paths: see "Signal mutation is FULLY bash-owned on
               # BOTH paths" above. A deep non-recurring close RESETS routine_streak_global via bash.
               # Rationale (WHY): core/config/rationale/signal-mutation.md
              # Block A — per-goal streak:
              IF outcome_class == routine:
                routine_streaks[goal.id] += 1
                IF routine_streaks[goal.id] ≥ 5:
                    outcome_class = deep    # FLIP — Block B sees this
                    routine_streaks[goal.id] = 0
              ELIF outcome_class == deep:
                routine_streaks[goal.id] = 0
              # Block B — session signals (re-reads outcome_class after Block A):
              IF outcome_class == routine:
                session_signals.routine_streak_global += 1
                session_signals.routine_count_total += 1
                session_signals.productive_streak = 0
              ELSE:
                session_signals.routine_streak_global = 0
                session_signals.productive_streak += 1
                # Rationale (WHY these resets): core/config/rationale/signal-mutation.md
                session_signals.consecutive_blocked_sleeps = 0
                # consecutive_goal_failures = 0 (if goal.id != last_failed): Phase 5.3 script
              # Block C — global + ratio anti-drift (may flip again):
              IF routine_streak_global ≥ recurring.routine_streak_global_ceiling
                 (default 5; was 8 before 2026-05-12):
                  outcome_class=deep; routine_streak_global=0
              IF outcome_class==routine AND goals_completed ≥6
                 AND (routine_count_total / goals_completed) > 0.80: outcome_class=deep
              # Block D — count productive only AFTER all reclassification:
              IF outcome_class == deep: productive_goals_this_session += 1
  Phase 4.55. Reasoning snapshot write (pre-verify flush). Renamed from 4.5
              to disambiguate from aspirations-execute Phase 4.5 (Knowledge
              Reconciliation) — g-240-41.
  Phase 4.7.  Bash: load-iteration-close-digest.sh → IF path returned: Read it.
              (context-reads dedup; fires once per session then no-ops.)
  Phase 5.    Bash: iteration-close.sh --phase verify --goal {goal.id}
              --status {completed|blocked|skipped|released} --source {world|agent}
              --outcome {deep|routine} [--summary "..."]
              # --outcome is REQUIRED (g-248-72): without it outcome_class
              # never lands on the goal record.
              # Up to 25 min when the domain-suite gate fires (g-375-02): if
              # moved to background, wait as told; if killed, re-run ONCE with
              # run_in_background.
  Phase 5.3.  Attribution — IF completed: no call (verify already cleared the claim)
              ELIF released: no call (verify already released it, g-115-4113)
              ELIF non-terminal: aspirations-release.sh {goal.id} --source {source}
              # RELEASED PARTIAL UNIT → SKIP Phase 8 AND Phase 12; go straight to
              # productivity-check (g-115-9994). Both call _assert_verify_landed, which
              # REFUSES a released unit — correctly, its counters must not bump. Never
              # force the goal terminal to satisfy the refusal (guard-6733). Answer the
              # Phase 12 residue by hand, then productivity-check, then terminal pair.
               # SOURCE-AGNOSTIC since g-306-249: the RELEASE half that has to move with the Phase 4
               # claim guard above. A claim with no matching release strands a claim on every
               # recurring cadence goal (neither recurring-close.sh nor iteration-close.sh touches
               # `claimed_by`). Rationale (WHY, with the positive control): core/config/rationale/aspirations-loop-digest-phase-notes.md § Phase 5.3
              # COMPLETED needs no call (g-115-10090): do_verify's status write clears the
              # claim, and a recurring goal's complete-by runs inside it (IS_RECURRING);
              # a second complete-by only re-stamps completed_at.
               # NET, not owner: stranded-claim-sweep.py releases anything missed, minutes-to-hours
               # late and with no board pairing. Do not read it as license to skip the release here.
              # Rationale (WHY this increment pairs with Block B reset):
              #   core/config/rationale/circuit-breaker.md
              Bash: goal-failure-counter.sh record --goal-id {goal.id}
                    --verify-outcome {verify_outcome} --outcome {deep|routine}
              # Same goal fails: count += 1; new goal: 1; deep completion of
              # another goal: 0. Locked WM write; prints JSON with trip.
  Phase 5.5.  Circuit breaker — IF that JSON's trip is true (count ≥ 3):
              defer current goal + board escalation (circuit_breaker_notify
              user notify), then Bash: goal-failure-counter.sh reset
              (consecutive_goal_failures = 0, so the next attempt counts fresh).
  Phase 5.7.  Review gate — world+completed+code-category → board review-request.
  Phase 6.    Bash: execution-diary.sh phase-start phase-6-spark --goal {goal.id}
              Skill(aspirations-spark) — deep: full; routine: creative+hypothesis (bounded).
              Bash: phase-close.sh --phase phase-6-spark --goal {goal.id} --checkpoint spark
              # RECURRING SHORTCUT NOTE (g-115-977): recurring-close.sh wraps
              # Phase 5/8/12 but NOT Phase 6. For recurring goals closed via
              # the shortcut, follow recurring-close.sh's outcome-aware terminal
              # imperative — when stdout reports OUTCOME=deep, fire
              # Skill(aspirations-spark) BEFORE Skill(aspirations) LOOP_CONTINUE.
              # When OUTCOME=routine, spark is skipped per the standard rule.
              # The post-flip outcome on recurring-close.sh stdout is authoritative
              # (Block A/C may have flipped routine→deep — the imperative reflects
              # the FINAL classification).
  Phase 7-7.6 Completion review — aspiration_fully_complete → /aspirations-complete-review;
              recurring-only leftovers → /aspirations-complete-review functionally_complete=true.
  Phase 8.    Bash: iteration-close.sh --phase state-update …
              # state-update internally chains (in order): meta last_updated,
              # work_class/recurring lookup, wm-append goals_completed_this_session,
              # team-state recent_completions append, journal-append.sh, then
              # iteration-commit.sh on deep outcomes (g-280-03 — wraps
              # post-execution.md Step 2 commit ceremony in PROJECT_ROOT; routine
              # outcomes no-op; commit failures are fail-open and logged).
  Phase 8-stop Bash: loop-tail.sh   # timeout 480000: STOP, TREE/EVOLVE/CTX (8.8), STATE (10)
               STOP: requested (rc 10, nothing else ran): rm checkpoint;
               goals_completed_this_session += 1; LOOP_CONTINUE (Phase -1.4 handles stop).
  Phase 8.0.5 / 8.0.6 BASH-ENFORCED (g-248-75) — iteration-close.sh state-update
              fires tree-encoding-drift-gate.sh, which is the SINGLE WRITER
              for goals_since_last_tree_update. The gate increments the
              counter by 1 and, on threshold cross (config knob
              tree_encoding_drift_threshold, default 3), sets
              force_tree_encoding="true" sentinel + resets counter to 0.
              LLM no longer responsible. DO NOT include
              goals_since_last_tree_update in the loop_state JSON written
              at LOOP_CONTINUE — bash owns it; LLM serialization would
              clobber bash writes within the same iteration. The next
              iteration's Phase -0.5 restore picks up the bash value.
  Phase 8.1   BASH-OWNED (iteration-close, g-001-217): touched-set add, sessions_active bump.
  Phase 8.7   Every `tree_debt_check.interval_goals` AND debt>threshold: /tree maintain
              (--backlog when debt > threshold*3).
              # g-115-5421: "debt" = the ACTIONABLE total from
              #   Bash: tree-read.sh --debt  (raw population in its raw block)
              # Rationale (WHY the g-115-81 backstop exists):
              #   core/config/rationale/maintenance-tick.md
  Phase 8.8   MAINTENANCE TICK, on loop-tail.sh's lines ("tight" = pct_to_autocompact >= 85):
                # Skip on tight only quoting its CTX line (no banner → no skip; never
                # narrate the zone without it). A skill run since loop-tail.sh makes a later
                # line stale: re-run once the [script] it names (CTX: context-budget-banner.sh).
                TREE: fire {args} → /tree maintain {args}   # even in tight unless tight_zone_skip
                TREE: error → say which input failed; skip this tick.
                EVOLVE: fire AND not tight (evolution.tight_zone_skip defaults true):
                  → /aspirations-evolve
  Phase 9.    EVOLUTION — check_cadence_triggers() + (deep-only) check_performance_triggers();
              each fired trigger → /aspirations-evolve (respect max_evolutions_per_session).
  Phase 10.   STATE (loop-tail.sh) not RUNNING → BREAK → session-end consolidation.
  Phase 11.   WORKING MEMORY MAINTENANCE:
                sensory_buffer>20 → overflow (≥0.40 → encoding_queue, <0.15 → discard);
                encoding_queue ≥2 → drain top 1 item to tree;
                every 5 goals → /tree maintain;
                wm-ages.sh (flag stale >30m); wm-prune.sh.
  Phase 12.   LEARNING GATE — Bash: iteration-close.sh --phase learning-gate …;
          residue: meta-signal question, forced-encoding catch, unreflected /review-hypotheses,
          act on its cadence: line (periodic reflection, full-cycle).
        Productivity check — Bash: iteration-close.sh --phase productivity-check.
        rm -f agents/<agent>/session/iteration-checkpoint.json.

LOOP_CONTINUE:
  # LOOP_CONTINUE makes NO loop_state write (g-283-04/05/06, g-115-1561): bash gates own
  # the counters + accumulators; the only residual LLM writes are the two slot-specific
  # read-merge-writes in "LLM-owned fields" above. Pinned by
  # test_compact_restore_loop_state_shape.py (g-283-03), test_loop_state_counter_advance.py.
  # Rationale (WHY): core/config/rationale/aspirations-loop-digest-phase-notes.md § LOOP_CONTINUE
  Skill('aspirations') with args='loop'
```

## LOOP_CONTINUE contract (non-negotiable)

1. Last action MUST be the `Skill()` tool call (not text output).
2. `loop_state` counters + accumulators are bash-gate-owned (no full-slot
   LLM mirror). The bash gates write the iteration state variables including
   `routine_streaks` and — as of g-115-1561 — `evolutions` / `last_evolution_at`
   / `alignment_check_at` / `touched`. The ONLY remaining LLM writes are the two
   narrow slot-specific read-merge-writes named in "LLM-owned fields" above
   (learning-gate circuit-breaker pair; all-blocked idle_fallback/backoff). If a
   bash-owned counter silently corrupts, that's a bash-gate bug to fix in the
   writer, not by reviving a full LLM mirror.
3. NEVER substitute inline text or a plain comment for the `Skill()` call.
4. The Skill() re-enters `/aspirations loop` which re-runs Phase -1.4
   (stop-requested), Phase -0.5 (restore), then this iteration body.
