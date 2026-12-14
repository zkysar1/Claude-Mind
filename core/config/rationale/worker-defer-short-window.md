# Rationale: Short-window shape for worker-loop not-due release

Referenced from `.claude/skills/worker-loop/SKILL.md` Phase 4a (the release-path
defer). Explains when to write NO `defer_reason` and let the stored predicate be
the sole net.

## The defect the shape fixes

The longer-window shape (SKILL.md lines 309-316) tells a not-due release to write
`defer_reason "precondition_unmet: <gate>"` in the same step. For a wait on a peer
board post with a short window to act (a billed place, a SLOT OPEN, a TURN), a net
time in the defer text is extracted into `deferred_until` and a dateless defer is
cleared only by the recheck sweep, which skips a defer younger than 2 h. So the goal
can stay hidden after its wake predicate passes.

Measured: two goals released with the recipe on 2026-12-10 and hidden past their own
stored wait: g-374-16985 (released 14:44Z, deferred_until 2026-12-11T14:00:00) and
g-370-09 (released 15:06Z, deferred_until 2026-12-10T18:30:00); each predicate wakes
on an early event and holds its own net inside the command, so the date added only a
hold, and both were cleared by hand at 15:13Z and 15:14Z.

## The short-window shape

When the wake is a peer's board post, a SLOT OPEN, a TURN, or any event whose window
to act is under 2 h:

1. **Store the wait as a structured `command_succeeds` predicate** via
   `goal-precondition-set.sh` (guard-4306), even when verification is null.
2. **Set `deferred_until` to the release's own at-time** (so the selector does not
   hide it behind a future net).
3. **Write NO `defer_reason`.** A date in a `precondition_unmet` defer is a hold,
   not a net; the predicate is the net.

Cite the tree node `defer-time-gate-pair-ownership` (decision rule: "write no defer
when the window to act is shorter than 2 h").

Keep the longer-window shape above for gates the predicate cannot test (elapsed
time, a deploy, a partner's leg with a known duration).

## Why the predicate is the net, not the date

`precondition-defer-recheck.py` (Phase 0.5b.3) evaluates `goal.verification.preconditions`
through `predicate.evaluate_all`. It reads **nothing** in `defer_reason`. A goal with
zero structured predicates is counted `skipped_free_form`. So the predicate is the
only thing the sweep can evaluate; the defer text is narrative.

A `deferred_until` in the future makes BOTH recheck sweeps skip the goal on purpose
(its eligibility loop does `if g.get("deferred_until"): continue`). Setting it to the
release's own at-time means the selector does not hide the goal behind a future net,
and the predicate is the sole clearing event.

## Cross-references

- Tree node: `world/knowledge/tree/system/system-constraints-loop/gate-design-and-silent-pass/capability-routing-enforcement/defer-time-gate-pair-ownership.md`
- Rationale: `core/config/rationale/worker-defer-predicate.md` (why the prefix alone is insufficient)
- Guard: guard-4306 (store the gate as a predicate on ANY box)
- Guard: guard-5155 (L1/L2 liveness requirements)
- Goal: g-378-17491 (this fix)
- Goals measured: g-374-16985, g-370-09 (cleared by hand after hidden past their own wait)