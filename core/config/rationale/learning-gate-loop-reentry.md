# Rationale: Why the learning gate's LOOP_CONTINUE makes no `loop_state` write

Referenced from `.claude/skills/aspirations-learning-gate/SKILL.md` § Loop Re-Entry
and `core/config/iteration-close-digest.md` § After learning-gate.

## What changed

The skill used to end with a read-merge-write: `wm-read.sh loop_state --json`, an
overlay onto the fresh read, then `wm-set.sh loop_state` and the `Skill()` call.
By the time g-115-1561 moved the last four overlaid fields to bash writers and
`goal-failure-counter.py` took the circuit-breaker pair, the overlay list was
empty: the block read the slot and wrote the same value back. That write did
nothing useful, and any bash gate that wrote `loop_state` between the read and
the write was reverted by it, the clobber class the block was written to
prevent. The hot path carried the same instruction: the iteration-close
digest's § After learning-gate line said "save `loop_state` to WM" before the
`Skill()` call, after every goal close. A gate write can land in that window:
when a slow deep-outcome state-update is backgrounded, the digest has the model
go on through learning-gate and productivity-check at once, and
`iteration-close.sh` runs `tree-encoding-drift-gate.sh` (the single writer of
`signals.goals_since_last_tree_update`) after the git commit, so it can write
while the model closes. The daemon's merge gate floors only `goals_completed`,
`productive_goals` and `counted_goals_this_session` on a `loop_state` set
(`loop-state-merge-gate.py` `_MONOTONIC_*_FIELDS`); a signal, a streak or
`touched` written in that window has no such floor. So both became the `Skill()` call
alone, the same contract as the orchestrator's LOOP_CONTINUE
(`aspirations-loop-digest-phase-notes.md` § LOOP_CONTINUE). No model write of
`loop_state` is left: the last, the all-blocked path's fallback counter, went on
2026-12-26 with the goal it counted.

`loop_state` stays a protected slot (`memory-pipeline.yaml` `protected_slots`), so
the `slot_meta` stamp this write used to advance is not read for eviction.

## The comment text the block carried (moved verbatim, comment markers removed)

READ-MERGE-WRITE, never a bare overwrite (g-115-1072). The bash gates
(loop-state-bump-counters.py Phase 8; recurring-loop-state-mutate.py) are the
SINGLE WRITERS for the counters + most signals — they wrote authoritative
values to the WM FILE this iteration, invisible to the orchestrator's in-memory
copy (synced at Phase -0.5). A bare `echo '<loop_state as JSON>' | wm-set.sh
loop_state` from stale variables REVERTS them (goals_completed 47→46, dropped
counted_goals). Slot-specific, so siblings like pending_phase_6_spark survive —
the exact reversion signature. g-283 retired the per-iteration mirror but left
THIS overwrite; this completes it. Same pattern as aspirations-all-blocked Step
B3 and recurring-close.sh's documented contract.

g-115-1561: evolutions / last_evolution_at / alignment_check_at / touched are
now BASH-OWNED (loop-state-bump-counters.py: --goal-id increments alignment +
touched every close; --reset-alignment at aspirations-select; --evolution-fired
at aspirations-evolve). They are NO LONGER overlaid here — overlaying the
in-context copies would CLOBBER the bash writes (e.g. select fires
--reset-alignment → disk=0 → iteration-close --goal-id → disk=1; a stale
in-context overlay of 0 reverts it). The four were orphaned BECAUSE this
LLM overlay was unreliable (zeta g-115-1557: touched=[] universally despite
68-76 goals); bash ownership is the fix. The circuit-breaker pair is bash-owned
too (goal-failure-counter.sh, loop Phase 5.3/5.5): do not overlay it. Never
replace merged.signals wholesale; write back the fresh read unchanged.

## What guards it

verify-learning row `loop-state-persistence-learning-gate` passes only when the
skill has no `wm-set.sh loop_state` at all. It used to require the
`wm-read.sh loop_state` half of the read-merge-write; both rows keep g-115-1072's
intent, that the skill never writes `loop_state` from stale variables.
