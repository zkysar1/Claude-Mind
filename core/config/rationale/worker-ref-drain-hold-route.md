# Rationale: the drain's hold route (`worker-ref-consume.sh --merge <ref> --hold`)

Referenced from `core/scripts/worker_ref_drain_hold.py` and the header of
`core/scripts/worker-ref-consume.sh`. Why a carrier tip that touches an agent's queue ledger
gets its own landing route (g-306-506 unit (b), from the g-306-284 occurrences), and why that
route is built the way it is.

## Why a plain merge is the wrong route for a queue ledger

`agents/<agent>/aspirations.jsonl` is one JSONL line per aspiration, and each line carries every
goal in it. A carrier's copy of that file is a snapshot from the day its Body forked. When the
live queue has moved since, git merges the two edits without a conflict whenever they touch
different lines, or far-apart lines of one file, and the stale line is applied silently
(guard-6539, rb-12157). Nothing in the merge says so, and the by-record audit that follows reads
against the merge RESULT: at occurrence 365 a merge result had swapped two goal ids and the
audit read it as CLEARS. A plain merge also refuses outright when it would change a queue ledger
that has an uncommitted edit, and the running session rewrites its own queue all day, so the
dirty ledger is the normal state, not an accident.

Measured on the box that built the route, read-only, with `--hold --dry-run` over the 17
`refs/workers/*` carrier refs live there: 12 would land, 4 were already merged, 1 was refused
(merge-conflict). Of the 12, four had a queue ledger whose merge result differs from HEAD's.
Three of them (one agent's queue, one aspiration each) would have dropped 2 goals and changed
`archived_census`; the fourth (another agent's queue) differs in bytes only, with no record
different. A clean-looking `--merge` of any of the three would have shipped the first kind.

## Why plumbing and `--ff-only`, not a merge followed by a reset of the held paths

`git merge-tree --write-tree` computes the merge result without touching the index or the work
tree. Each held path is then set back to HEAD's blob in a throw-away index (`GIT_INDEX_FILE` in
a temp dir, `read-tree`, `update-index -z --index-info`, `write-tree`), `commit-tree` makes the
two-parent commit (HEAD first, the tip second), and `git merge --ff-only` moves the branch. Either
HEAD reaches the finished commit or nothing moved. The route has no half-merged state to clean
up: no MERGE_HEAD, no conflict markers, no window in which the work tree holds the stale line. The
alternative, `merge --no-commit` and then `checkout HEAD -- <held>`, has all of those windows and
still refuses on a dirty queue ledger.

A held path is identical in HEAD and in the new commit, so the fast-forward never writes it, and
an uncommitted edit to a queue ledger survives the landing
(`test_a_dirty_queue_ledger_does_not_block_the_hold_and_survives_it`, with
`test_a_plain_merge_of_the_same_dirty_queue_is_refused` as its control: same state, plain route,
refused). The tip is the second parent, so it stays reachable from HEAD and the retire gate
(`--retire`) accepts it later; the hold keeps queue edits OUT of the tree, not the tip out of the
history.

`commit-tree` is plumbing and runs no commit hooks. The `commit-msg` gates test MERGE_HEAD and
skip merge commits in any case, so nothing they enforce is bypassed for a merge commit written
by hand. The fast-forward does run `post-merge`, which recycles the runtime daemon only when
daemon code came in.

## Why this held set

Every `agents/*/aspirations.jsonl` tracked at HEAD, plus each `--hold-path` the caller names,
which must be a regular file tracked at HEAD (mode 100644 or 100755): a hold needs a HEAD blob
to hold at, and anything else is refused with nothing changed. A path is held at HEAD's blob AND
HEAD's mode, and a mode-only change by the tip is named as such. A tip that DELETES a held path
is held too, because a deletion is the same stale-snapshot class. A queue ledger that is NEW in
the tip lands: it has no HEAD blob and no lineage to go stale. Other ledgers (changelogs and
the like) are not in the default set because the documented hazard is the queue; the caller adds
them by name.

## Why a conflict is refused even inside a held path

Holding would settle a conflict in a queue ledger (HEAD's side wins by construction). The route
does not, because a conflict means two Bodies edited the same lines and which one stands is the
reducer's judgment, not a default. It refuses with `merge-conflict`, changes nothing, and the
reducer uses a plain `--merge`, which surfaces the conflict as it always has. Every other
refusal follows the same shape: a code, a sentence, HEAD and refs unchanged (`tip-moved`,
`index-not-empty`, `held-set-unreadable`, `held-tree-wrong`, `ff-refused`, and the rest in the
module's docstring).

## Why the report never decides

For each held path that differs from the merge result, `compare_ledgers` reads HEAD's blob
against the merge result's by record: aspirations by `id`, goals inside `goals[]` by
(`id`, `alloc_nonce`). The same id under another nonce is an ID REUSE and never a change, the
distinction occurrence 365 needed. Order-only differences are named as order-only. A ledger it
cannot key (unparsable, a repeated id, rows with no id) falls back to line counts, or to
UNREADABLE, and is STILL held: the report informs the reducer's decision about whether a tip's
queue edits are worth re-applying by hand, and the hold does not wait on it. A report that gated
the hold would put the stale line back in the one case the report could not read.

## Why the landing re-reads itself

After the move, `check_landed` asserts from git alone: HEAD is the commit just made, its first
parent is the pre-merge HEAD and its second is the tip, there is no third parent, the tip is an
ancestor of HEAD, every held path is at its pre-merge blob, HEAD's tree is the held tree, and no
path outside the held set differs from the plain merge result. A failed assertion is exit 4:
HEAD HAS MOVED, so it is not a refusal and nothing can be retried; the lines above the verdict
say which claim broke, and the reducer reads them before pushing. Exit 0 is landed (or already
merged, or a dry run), the module's 3 is a refusal with nothing changed, and the shell maps 3 to
its existing 1 so a caller that already tests `--merge` for "refused, nothing changed" reads the
hold the same way. `--tip` is reused as the audited tip, with the meaning it has for `--carry`:
the tip the caller audited, so a ref that moved after the audit is refused as `tip-moved`.

## What pins it

94 tests on real git repos (a bare origin and a clone), 85 single-site mutations of the module
and the shell script each killed by the named test. Two of the first run's results are worth
carrying. The git tail of an `ff-refused` message was never pinned: the word the test looked for
("overwritten") is in the fixed text, so dropping git's own lines survived until the assertion
moved to the file name git prints. And a missing `-z` on `update-index --index-info` survived the
single-ledger hold test (the lone entry is still applied) and was killed only by the test that
holds two ledgers (`test_every_tracked_queue_ledger_is_held`).

## Not in this module

The `--drain` plan does not yet name the hold route per tip, and nothing picks the route from a
plan's changed paths; the unit that turns the plan into a terminating loop makes that choice.
The route only lands a tip the caller already selected.

## Cross-references

- g-306-284 (occurrences 255, 303, 364, 365) — the hand protocol and the incidents
- g-306-506 — the goal; this is unit (b)
- guard-6539, rb-12157 — a clean merge applies a stale queue line; diff per record first
- `worker-ref-drain-plan.md` — the read-only plan and the landing check this route sits beside
- `worker-ref-retire-gate.md` — why the tip stays reachable for `--retire`
- `core/scripts/worker_ref_drain_hold.py`, `core/scripts/worker-ref-consume.sh`,
  `core/scripts/tests/test_worker_ref_drain_hold.py`
