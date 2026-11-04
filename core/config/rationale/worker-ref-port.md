# Rationale: The path carry from a live worker ref (`--port`)

Referenced from `core/scripts/worker_ref_port.py` and the header of
`core/scripts/worker-ref-consume.sh`. Why a reducer can take named files from a worker ref that
is still live without merging it, why the mode is a module of its own, and what its simulation can
and cannot prove.

## Why a path carry exists

A live ref (its Body still holds a goal) sometimes carries one file the reducer needs now. The
two obvious moves are both wrong. Merging imports the ref's whole unfinished chain. And
`git checkout <ref> -- <path>` replaces HEAD's whole file with the ref's, discarding whatever
HEAD gained on it since the ref forked (guard-6624). The hand protocol (g-306-284 occurrence 294,
rb-12650) was: carry byte-identical blobs, prove HEAD had gained nothing on them, prove by
simulation that the carry strands none of the ref's other commits, and show the simulation can
say no. `worker_ref_port.py` is that protocol, with each proof a refusal instead of a step the
operator remembers.

## Why a module of its own, and why `--port`

`--carry <ref>` in `worker-ref-consume.sh` already means the ledger bookkeeping of an unmerged tip
(`worker_ref_carries.py`). A second meaning on one flag, for a command that moves HEAD, is a
misuse waiting for a tired operator. The hold route (`worker_ref_drain_hold.py`) lands a MERGE:
two parents, the ref consumed. The port lands a single-parent commit and leaves the ref live.
Different commit shapes, different post-conditions and different refusals, so sharing a module
would mean sharing code paths that must not share behaviour. Another Body held a claim on the
hold module and the shell script when this was written (g-306-506); a new module kept the shared
surface to the flag wiring.

## Why the commit has one parent

A merge would make the ref's tip an ancestor of HEAD and retire the ref's unfinished chain
into main. The port commit has HEAD as its only parent, so `merge-base --is-ancestor <tip> HEAD`
stays false and the ref's other commits stay on the ref, to be merged by its owner later. That
later merge is clean exactly when the carried hunks are identical on both sides, which is what the
simulation checks beforehand and `check_landed` re-checks afterwards.

## Why the simulation needs `--from` to mean anything

For a carry sourced from the ref's TIP the simulation is a tautology, and that is derived, not
measured. A carried path has HEAD's copy equal to the merge base's, and after the carry it equals
the tip's. A three-way merge of the ref's tip onto HEAD then sees the tip's copy on both sides,
which cannot conflict and gives the tip's copy as the result, exactly what the merge gave before
the carry. `strands` and `tree-differs` cannot fire.

The simulation has content when the source is an EARLIER commit of the ref (`--from <commit>`) and
a later commit on the ref edits the same hunk again: HEAD then holds the earlier version, the
tip holds the later one, and the three-way merge conflicts in that file. That is rb-12650's
failure, the carry that strands every other commit on the ref. The tests pin both directions
with one fixture shape: the earlier commit's file the later commit never touches lands, the same
earlier commit's file the later one re-edits is refused `strands`, and the tip's own copy of that
file lands.

The tip-sourced path still runs the simulation. The preconditions that make it a tautology are
checked by the same code that checks everything else, and one code path is easier to trust than a
shortcut that skips the check when the argument happens to be the tip.

## How the control is built, and why it matters more than the yes

A yes from a probe that cannot say no proves nothing (rb-12650). So the simulation is only
accepted together with a positive control: take the scratch commit (HEAD with the carry applied,
on no ref), edit ONE carried hunk on top of it, and merge the ref's tip onto that. The merge must
conflict in the edited file. If it does not, the run is refused `probe-blind` and nothing is
committed.

The edit is chosen from the diff between the merge base's copy and the source's copy, so it lands
inside a region the ref actually changed:

- a changed region with lines on the new side gets a marker appended to its first line;
- a pure deletion gets a marker line inserted where the lines were removed;
- a new file (no merge-base copy) gets any other content, which is an add/add conflict;
- a binary file has no hunk header, so a marker is appended and any other content conflicts.

A control whose conflicts do not include the edited file does not count either: the probe has
to show it sees an edit to THIS file. Files that already conflict at baseline are skipped as
control candidates, since a conflict there says nothing about the carry.

## What the simulation cannot see

- **Merge drivers.** rb-12650 says merge-tree runs none; the 2026-10-05 amendment to rb-6101
  measured the opposite on git 2.43.0 (a registered driver ran, and `merge-tree --write-tree`
  gave the real merge's tree). This box runs 2.43.0 with the ledger drivers registered. A path
  whose attribute names a driver the clone has not registered conflicts in merge-tree and in the
  real merge alike (rb-6101 amendment, case d; guard-1290 names that case), so the verdict stays
  faithful there too.
- **A driver that resolves every overlap.** Measured on 2.43.0 with `merge=union`: the control
  edit on a union-merged file merges clean (rc 0), while the same edit on a plain file
  conflicts (rc 1). A union-merged path can therefore never show the control conflicting, and the
  port refuses it `probe-blind`. That is the safe direction: it refuses rather than land on an
  unproven yes. Such a file is outside this mode's scope.
- **One control for the whole batch.** The control takes the first carried file, in sorted path
  order, that has a hunk to edit. A union-merged file that sorts ahead of a plain one blocks a
  batch the plain file could have proven. The remedy today is to carry the files in separate
  runs; the limitation is stated here rather than coded around.
- **Renames.** Paths are exact. A file the ref renamed is `absent-at-source` under its old name
  and a new file under its new one; merge-tree's rename pairing is not modelled.
- **Time.** A clean simulation describes HEAD and the ref as they are now (rb-12650, second
  complement). After the carry, an edit on main to the carried hunks strands the ref again unless
  the ref has merged main first; `check_landed` re-runs merge-tree once right after the landing
  and cannot see what is edited later.

## What is asserted after the landing, and why

`check_landed` reads what is at HEAD, never what the run intended: HEAD is the commit this run
made; its first parent is the pre-carry HEAD and it has no second parent; each carried path has
the source's mode and blob (byte identity, rb-7461); the set of paths that differ from the
pre-carry HEAD is exactly the carried set (delta equality, rb-100466); HEAD's tree is the tree the
run built; and merge-tree of HEAD against the tip adds no conflict and, when the baseline was
clean, gives the same tree as before. A failure after the fast-forward is reported as
`ASSERT FAILED` with exit 4, because HEAD has moved and the operator needs to read before pushing.

## Why exit 3 from the helper is exit 1 from the shell

The helper keeps the three outcomes apart (0 landed, already carried or merged, or dry run; 3
refused with nothing changed; 4 landed but an assertion failed). The hold route's contract in
the shell script, which the port copies, is that a refusal is 1, so the dispatch maps 3 to 1 and
lets 0 and 4 through. A caller that needs the finer split runs the helper directly or reads
`--json`.

## Cross-references

- rb-12650 — the carry hazard, the pre-landing simulation and its positive control
- rb-6101 — merge-tree and merge drivers, with the 2026-10-05 amendment
- rb-100466, rb-7461 — delta equality and byte identity as the landing assertions
- guard-6624 — a checkout is not a carry; guard-1290 — a declared driver the clone never registered
- `worker-ref-drain-hold-route.md` — the sibling route that lands a merge (g-306-506)
- `core/scripts/worker_ref_port.py`, `core/scripts/worker-ref-consume.sh`,
  `core/scripts/tests/test_worker_ref_port.py`
