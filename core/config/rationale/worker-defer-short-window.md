# Rationale: Short-window shape for worker-loop not-due release

Referenced from `.claude/skills/worker-loop/SKILL.md` Phase 4a (the release-path
defer). Explains when to write NO `defer_reason` and let the stored predicate be
the sole net.

## The defect the shape fixes

The long-window shape (the SKILL.md Phase 4a release paragraph) tells a not-due release to write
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

## The release script now picks this shape (g-115-14563)

`worker-release.py` no longer waits for the caller to pass `--window short` when the
wait can be tested. For a not-due release with `--predicate-file` and no `--window`, it
runs the writer's own `--dry-run` first and reads `holds_now` (the wait fails now and is
not `selector_skip`). A wait that holds the goal is stored alone, with `deferred_until`
set and no `defer_reason`: the failing wait hides the goal, and the first select-walk
after it passes offers the goal, where the pair waited for the reducer sweep. A wait
that already passes, a `selector_skip` wait, or a dry run that cannot answer keeps the
pair. `--window short` and `--window long` still force either shape, and `--window short`
needs a wait to store: `--predicate-file`, `--waits-on` or a moment in `--gate`. Words
alone are refused in either shape (g-353-13854, `worker-defer-predicate.md`).

One invariant sits under item 2 above. A not-due release holds the goal out of every
walk for 12 h by itself (`reducer_selection_policy.goal_not_due_release_at`), and only
a `deferred_until` at or after the release's own stamp, or a wait that carries a time
anchor, ends that hold. The script therefore reads the time when the `deferred_until`
step runs, after the release has landed, never when the plan was built: a plan-time
value can be older than the stamp the release writes when the release lands in a later
second. No goal measured so far was hit (12 goals with a `deferred_until` within 10
minutes of a release show differences of zero or more), so this is a latent race the
change closes, not a measured loss.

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
- Goal: g-378-17491 (the short-window shape)
- Goal: g-115-14563 (the script picks the shape from the writer dry run; tests test_worker_release.py and test_worker_release_wake.py)
- Goals measured: g-374-16985, g-370-09 (cleared by hand after hidden past their own wait)