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

## Why an allowlist of wanted files, and why it reads the tree to commit

Holding the queue ledgers answers one hazard (a stale snapshot applied silently). The hand
landings that preceded the route (g-306-284 occurrence 363) carried a second precondition the
route did not check: the new tree differs from the previous HEAD in exactly the files the
operator wanted, and nowhere else. `--wanted <path>` (repeatable, exact files) states that
claim, and the route refuses with `outside-wanted` when it fails, before any commit.

The comparison is HEAD's tree against the HELD tree (the tree that would be committed), not
against the plain merge result. The merge result still holds the stale ledger line, so
comparing it would refuse every payload tip that also carries a stale ledger, which is the very
case the route exists for; comparing the held tree makes the pin part of what is checked. With
the pin taken out, the same landing is refused and names the ledger
(`test_without_the_pin_the_same_landing_is_refused_and_names_the_ledger`), so the allowlist and
the pin test each other.

Two shapes are deliberately not refusals. A wanted path the landing leaves alone is reported
as unchanged: the dangerous direction is a change nobody asked for, and a mistyped wanted path
can only fail to cover a change, which the first check then catches. A wanted path whose result
is a blend of the tip's edits and HEAD's own (HEAD moved the same file since the tip forked) is
reported as a blend: the hand landings recorded a byte-for-byte copy of the tip's file as their
precondition, and the operator reads the line and decides, as the by-record report already asks
them to. A path both held and wanted is refused (`wanted-is-held`), because the pin wins and the
operator would believe the tip's copy had landed.

`--wanted` takes exact file paths. A directory is not expanded: a tip that adds thirty files
needs thirty names, and the refusal lists the ones missing. The unit that picks the route from
a drain plan can generate the list; this module does not guess it.

## Why the report prints before the commit

The by-record report is the evidence for the decision to land, so it reaches the terminal while
HEAD has not moved. `run_hold` takes an optional `emit(line)` and calls it as soon as the report
is built (held rows first, then the wanted rows once the allowlist has passed), before
`commit-tree`. The result carries `emitted: true`, and `render` leaves those lines out of its
own output so a line is never printed twice. A refusal after the report (including
`outside-wanted`) keeps the flag, so the operator still sees what the pin would have held back.
`--json` hands out nothing: its output is one document, and the rows ride inside it.
`test_the_by_record_report_is_handed_out_before_head_moves` reads HEAD at every emitted line.

## What pins it

124 test cases on real git repos (a bare origin and a clone). The first 85 single-site mutations
of the module and the shell script were each killed by the named test. The `--wanted` and
print-before-commit additions (g-115-13759) were proved by 33 more, all killed with the test
command run under `unshare -n`, among them the one the goal names, the pin removed (nine cases
go red, each of them a landing the allowlist then refuses). Two of the first run's results are
worth carrying. The git tail of an `ff-refused` message was never pinned: the word the test looked for
("overwritten") is in the fixed text, so dropping git's own lines survived until the assertion
moved to the file name git prints. And a missing `-z` on `update-index --index-info` survived the
single-ledger hold test (the lone entry is still applied) and was killed only by the test that
holds two ledgers (`test_every_tracked_queue_ledger_is_held`).

## Not in this module

The `--drain` plan does not yet name the hold route per tip, and nothing picks the route or
the `--hold-path` and `--wanted` lists from a plan's changed paths; the unit that turns the plan
into a terminating loop makes that choice. The route only lands a tip the caller already
selected.

Nor is the PATH carry here: taking named files from a LIVE ref onto HEAD without merging the
ref (g-306-284 occurrence 294). It needs checks this route does not have, and it lives in its
own module: `worker_ref_port.py`, reached as `worker-ref-consume.sh --port <ref> --wanted
<file>...`. Why it is separate, what its simulation can and cannot prove, and why `--carry` was
not the flag name: `worker-ref-port.md`.

## Cross-references

- g-306-284 (occurrences 255, 303, 364, 365) — the hand protocol and the incidents
- g-306-506 — the goal; this is unit (b)
- guard-6539, rb-12157 — a clean merge applies a stale queue line; diff per record first
- `worker-ref-drain-plan.md` — the read-only plan and the landing check this route sits beside
- `worker-ref-retire-gate.md` — why the tip stays reachable for `--retire`
- `worker-ref-port.md` — the path carry from a live ref (g-115-13759), the sibling route
- `core/scripts/worker_ref_drain_hold.py`, `core/scripts/worker-ref-consume.sh`,
  `core/scripts/tests/test_worker_ref_drain_hold.py`
