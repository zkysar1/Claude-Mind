# box_local default for machine-bound stored waits (g-378-20014)

## The defect

`core/scripts/gates/stored_waits.py:126` — `is_spent()` returns `is_crossed(entry, claimed_at) and entry.get("box_local") is not True`. A crossed wait with no `box_local` key is retired when the claim that stored it releases or closes. `core/scripts/goal-precondition-set.py` (the one writer for stored waits) never set `box_local` on any entry, so every `file_check` or `host_is` wait stored by a Body was retired on release — the box guard was lost and another box could claim a goal it cannot serve.

The consumer side (`stored_waits.py`) was already correct: `box_local=true` keeps a wait out of the retire (g-306-839). The gap was in the writer (g-353-13715; cf. g-370-12419, the box-local guard lineage).

## The fix

`machine_bound_defaults(entry)` in `goal-precondition-set.py` (lines ~170-178): for `file_check` and `host_is` predicate types, defaults `box_local=true` when the caller does not supply an explicit value. An explicit `box_local=false` from the caller always wins (opt-out preserved).

Applied after the `review_wait_defaults` block and before evaluation in `main()` (line ~740), so the held lookup (`same_wait`) and the stored payload both carry the default. No drop-set changes needed: `box_local` is caller content, not a writer mark, so `same_wait` compares it on both sides and a re-store of the same entry reads "unchanged".

## Why only file_check and host_is

The other 10 predicate types are not machine-bound: `command_succeeds`, `after_time`, `metric_threshold`, `pr_merged`, `pr_ready`, `review_verdict`, etc. are box-independent verdicts. Only `file_check` (this box's files) and `host_is` (this box's hostname) are machine-bound.

## Worker-loop guidance

When storing a `file_check` or `host_is` wait with `--predicate-file`, the writer now defaults `box_local=true` automatically. Set `box_local=false` explicitly only when the wait should retire on release (e.g. a wait that gates the next Body's claim, not this one). The release retire in `stored_waits.py` never drops a `box_local=true` wait.

Rationale: worker-defer-predicate.md, § Work bound to one machine (g-115-16129); g-378-20014.