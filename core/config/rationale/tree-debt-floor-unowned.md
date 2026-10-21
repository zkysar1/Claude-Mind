# WHY the Phase 8.8 debt floor compares `unowned_actionable`, not `total`

(g-115-12249.) The floor arm of the tree-maintenance cadence (Phase 8.8 of
`core/config/aspirations-loop-digest.md`) used to read:

```
IF (last_maintain_at older than hours_cadence) OR (debt >= debt_floor):
```

where `debt` = the `tree-read.sh --debt` **total** of actionable distill rows.
That fired `/tree maintain` every cycle on debt a standard pass cannot drain.

## The defect

The OWNERSHIP annotation of `/tree maintain` (and `tree.py
get_distill_candidates`, which joins the live + archive aspiration stores
fail-open via `_distill_owner_index`) licenses a pass to do only two things per
row:

- **CITE** a row already owned by an open goal — but only under the *strongest*
  ownership form, `owner_match == "title" AND owner_open is True`. A
  description-match open owner may be a census/enumeration goal that does not
  carry the distill drain, and a terminal (closed) owner is already spent, so
  neither is citable.
- **ACT** on every other row (decompose, distill, roll up) — the pass may only
  lower debt it can actually reach.

So of the `total` actionable rows, a subset is cite-only (unreachable to a
drain) and the rest is the pass's real work. When the floor compared `total`,
it counted the cite-only rows as debt a pass would go drain. It fired, the pass
ran and moved `0/1/0/0` rows, the number did not drop, and the floor re-fired —
a permanent re-arm on unreachable debt. (Measured in this goal's own history:
four consecutive passes moved `0/1/0/0` rows.)

This is the same defect class as g-115-5421: **a gate predicate that counts
rows the action it forces cannot reach.**

## The fix (strongest form, fail-toward-firing)

`tree.py --debt` now emits the split as code-derived fields, and the floor arm
consumes the reachable number:

```
IF (last_maintain_at older than hours_cadence) OR (unowned_actionable >= debt_floor):
```

- `owned_by_open` — the strongest-form citable rows: `owner_match == "title"`
  AND `owner_open is True`.
- `unowned_actionable` — `total - owned_by_open`: the rows the pass must ACT
  on. This is the number the floor now compares.

Two invariants are load-bearing and pinned in
`core/scripts/tests/test_tree_debt_unowned_floor.py`:

1. **Fail-toward-firing.** A row with no owner annotation (the fail-open join
   misses — `owner_open is None`) counts UNOWNED, never silently exempt. The
   floor must not be able to quiet itself by failing open.
2. **Only the wrong predicate changes.** `owned_by_open` / `unowned_actionable`
   are *additive*; `total`, `threshold`, `backlog_trigger`, and the
   `post_run_debt` byte-compat key order are unchanged. Do not widen a
   narrowing to make a number go down — the backlog-mode arm
   (`--backlog when debt >= debt_floor * 3`) and the `debt > threshold`
   consumers keep `total`.

## Live result

After the fix: `total=106`, `owned_by_open=34`, `unowned_actionable=72`,
`debt_floor=50`. The floor now compares `72 >= 50` — it **still fires**, but on
the reachable number. The gate is honest, not quiet. The 34 cite-only rows are
no longer mistaken for a drain the pass will perform.

A worker deliberately did NOT fire a live `/tree maintain` drain as a side
effect of this predicate fix (stated skip in the execution diary,
`2026-10-14T05:33:00`): a shared-world drain is high-blast-radius, LLM-per-node,
and hard to reverse, and it is not what an INVESTIGATE goal is for. Any live
`total` reduction is a separate, explicitly-authorized maintenance goal with a
dry-run preview, node-level diffs, and a rollback plan.
