# Rationale: precondition command allowlist (g-115-14441)

## The defect

A `verification.preconditions` entry of type `command_succeeds` whose command
is outside `predicate.py`'s `ALLOWED_COMMAND_PREFIXES` was accepted at every
write seam (rc 0 / 200), and `predicate.py` then refused it at EVERY
evaluation ("command not in allowlist"). The goal waited behind a condition no
sweep can clear — permanent, and invisible until someone read
`goal-selector blocked` or ran `predicate.py --goal`.

The failure shape is the worst kind: a write that reports success, and a goal
that silently never becomes evaluable.

## The fix

One shared helper — `_goal_fields.command_succeeds_allowlist_error` — wired
into four write seams:

1. **CLI add** — `aspirations.py::validate_verification` (the whole record is
   new, so every entry is checked).
2. **CLI update** — `aspirations.py::cmd_update_goal`, in-lock, introduced-only
   against the stored goal (a goal that already carries the entry can still
   have its outcomes edited).
3. **Daemon add** — `aspirations_write.py::_add_goal_once`, pre-pipeline 400.
4. **Daemon update** — `aspirations_write.py::_run_update_goal_gates` Layer 0h,
   introduced-only, fail-open (guard-142), beside Layers 0e/0f/0g.

The decision is `predicate._command_allowed` over
`predicate.ALLOWED_COMMAND_PREFIXES`, imported lazily: the write path and the
evaluator are computed from the same live constants, so they cannot drift. The
type/field resolution goes through `predicate.normalize_check`, so aliased
spellings (`command_check`, `test`, `grep`, and the `target`/`cmd`/`script`
field aliases) are judged exactly as the evaluator judges them.

Ownership boundaries kept deliberately narrow:

- A missing/empty `command` is a SHAPE problem the schema gate owns — the
  helper does not widen into it.
- Non-`command_succeeds` types are untouched.
- The daemon layers fail open: a gate that cannot run must not block.

## Why the worker-loop Phase 4a line

Write-time gates prevent the defect going forward, but a legacy carrier or an
out-of-band edit can still carry an un-evaluable precondition. Phase 4a tells
the writer to re-run `py -3 core/scripts/predicate.py --goal <id>` after the
verify judge and REWRITE or drop any un-evaluable precondition BEFORE closing —
never to close a goal it has just left un-evaluable.

## Why this lives here

`worker-loop/SKILL.md` is a hot-path file (loads every loop iteration); the
WHY narrative is routed here on demand, leaving a one-line pointer plus the
`Bash:` invocation in the source. The pinning test is
`core/scripts/tests/test_precondition_command_allowlist_g11514441.py`, whose
strongest case asserts the helper's verdict is exactly the negation of
`predicate._command_allowed` over a spread of commands — drift between the two
is structurally impossible.