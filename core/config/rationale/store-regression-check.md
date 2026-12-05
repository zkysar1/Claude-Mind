# Why the integrate step scans committed history for stale-copy overwrites (g-115-12657)

Holds the WHY for `core/scripts/store_regression_check.py` and its one caller,
`_ip_store_regression_check` in `core/scripts/iteration-push.sh`. Neither carries
the reasoning, and `worker-loop/SKILL.md` carries only the escalation branch.

## Why it reads committed history instead of guarding the write

The loss chain, measured 2026-10-15 (196 experience rows and two journal days): a box
whose copy of an append-only store is older than git's commits it whole (the launcher's
pre-launch commit, the self-heal commit in `iteration-push.sh`, or a session's own
commit), and the retention
step in `_ip_tick_churn_ff` put the older bytes back (until g-115-12850, below).
`experience.jsonl` is fence-only
and permanently disqualified from a merge handler (`governed-store-write-classes.md`),
and `append-only-stub-guard.py` covers handler-owned stores only, and only when the
working copy is smaller than HEAD. No write-time check exists for this class. One
placed at the commit sites would have to know which copy is newer, which is exactly
what a stale box cannot know. The committed history is where both copies meet, so the
scan compares every non-merge commit with its parent there.

It reports and never refuses. A commit-msg refusal leaves the index staged and strands
the box (guard-6555), and prevention is the fix in `_ip_tick_churn_ff` (g-115-12850):
it merges the copy with the incoming version through the file's own merge driver
(`tick_churn_merge.py`) instead of putting the old bytes back. The merge cannot use the
old HEAD as its base, because a copy older than HEAD would then read as a copy that
DELETED the rows it lacks and the ledger driver would drop them (measured), so the base
is the old HEAD without the rows upstream holds and the copy lacks. A copy the merge
changes nothing about still goes back byte for byte: the own-cloud cache decides from
raw bytes whether it may refresh a file (rb-3399). This scan stays as the detector for
every other way a stale copy reaches a commit, and it is the instrument that shows
whether the fix held.

## Why four rules, and not a share of rows

Any one of: young ids lost, archived ids back, raise-only counters backward, a past
journal day shortened. The last three are direct evidence that the committed file is
OLDER than its parent: no honest write lowers a counter that the framework's own merge
takes the MAX of (`git-merge-ayoai-ledger.py`), re-adds a row the archive already
holds, or shortens a day that is over.

A share-of-rows rule was replayed and rejected. Measured on the 11 index commits the
first replay flagged (share = rows removed minus rows added, over the parent's rows):

| commit set | commits | share of parent rows |
|---|---|---|
| real stale copies | 7 | 0.00, 0.00, 0.50, 0.61, 0.61, 8.24, 15.35 % |
| split sweeps (below) | 4 | 1.40, 4.00, 7.63, 7.83 % |

No threshold separates the sets. At 1% the rule sees 2 of the 7 real commits and fires
on all 4 split sweeps. An append in the same commit masks a net drop (the 0.00%
commit added 253 rows while losing 12), and a 7-row loss from a ~1,000-row index is
0.6%. Across the whole window the rule fired 35 times at 1% and 10 times at 5%, 7 of
those 10 being archive sweeps moving 43 to 108 rows.

## Why `lost` has an age floor

The first replay fired 11 index commits on "ids left the live index and are not in the
archive at that commit". Four of them were not losses. Their rows were 30 to 99 days old.
Each fire commit changed only the live index (the archive file is not among its changed
files), and the commit that holds the archive half is NOT an ancestor of it: made between
27 minutes and 41 hours BEFORE the fire commit's own time (`93fcc8a9d2` before
`65f2357d93` and `f8690a380c`, `0e3897a6e8` before `bc3b6217fb`, `dc87eb5622` before
`baedad5aab`). A sweep's live half and archive half had landed on two lines of history.
At HEAD every one of those 296 ids is in the archive.

The discriminator is the sweep's own rule. The sweep (the CLI in `experience.py` and the
daemon endpoint that actually runs, `experience_write.py`) moves a row only when it is
already flagged `archived`, or is at least 30 days old (`ARCHIVE_UNUSED_AFTER_DAYS`; 90
for the low-utility branch). So a row that is neither cannot have been swept, and left
because it was overwritten. `SWEEP_FLOOR_DAYS` repeats the constant, and
`test_the_sweep_floor_is_the_one_the_sweep_uses` reads it from BOTH copies, so a change to
the sweep fails the test instead of silently moving the rule. A row with neither a flag
nor a readable `created` date is NOT eligible: an unknown age must fire. None of the
lost rows in the window carried the flag; it is in the rule because the sweep has it.

What the floor costs: a stale copy that drops only sweep-eligible rows and rolls no
counter back is not flagged. It is not hidden either: the summary line counts the rows it
set aside (`sweep_eligible`). None of the 7 real commits had that shape (each lost young
rows and rolled 144 to 389 rows' counters back).

The first adjudication ("the ids returned later, so the loss was real") could not tell
a loss that was repaired from a move that was never a loss. Both look the same later.

## Why a watermark range and not "the commits this call merged"

A scan keyed to the merge it just ran is blind to the commits the box made itself and to
the ones the cron tick fast-forwarded in between loop calls (rb-11749: a detector whose
window is shorter than its caller's cadence is blind for the rest). So the scan covers
`watermark..HEAD`, and only a completed scan moves the watermark.

- The watermark is seeded at script start with HEAD, before any path can merge, so a
  tick's integrate or a crashed scan leaves its range for the next call. A dry-run
  writes nothing, as `--dry-run` promises.
- A tick (`--ff-only`, and its handed-off integrate) leaves the scan alone, as it leaves
  the defer streak alone: the directive prints once, and only the loop's caller acts on
  it. The loop's next `--no-push` call prints it.
- A deferred or conflicted integrate still scans: `_ip_defer_exit`, the one exit every
  deferral seam takes, calls the check before it exits. The range is the box's own
  commits as much as the merged ones and needs nothing from the merge, and a box whose
  integrate keeps conflicting (the g-306-315 wedge) is where unmerged local commits pile
  up. The first version scanned only below the integrate, so a wedged box was never
  scanned: its base file stayed at the seed across the two conflicted calls made after
  the code landed, and every test had used a clean merge. Two conflict tests (a stale and
  a benign local commit) and a conflicted-tick test now pin it.
- A cap (`--max-commits`, 300) or time budget (25 s) stops the scan, says how many
  commits it did not examine, and still advances the watermark: the alternative is a
  large range rescanned forever. A base the repo no longer knows is reported, not
  silently re-based.
- The directive reuses the `— ESCALATION REQUIRED (g-` headline, so the one predicate in
  `worker-loop/SKILL.md` Phase -0.3 covers it beside the merge-wedge lanes.

## Why a store that left git on purpose is retired, not fired (g-115-16885)

Moving the loop-written agent stores out of git is one commit that untracks them and ignores them.
It removes every row of every `experience.jsonl` and every journal day from git at once, which the
four rules read as the largest stale copy there could be: replayed on a three-commit repo, the
scan fired `lost=4` on the index and `journal_lines_removed=4` on the day file and exited 1, which
makes `iteration-push.sh` print its ESCALATION REQUIRED directive on every box. The directive's
remedy, a restore from the parent, would put the stores back into git.

A removed watched path is therefore retired, counted apart and not examined, when three conditions
hold, each for its own reason:

- Absent at the commit under scan. Only the commit that REMOVES a path from git is exempt: a stale
  copy committed while the store was still tracked lost its rows whatever became of the store later.
- Absent at the tip. A store that is back in the tip tree (forced in, or restored) was not retired,
  so the commit that removed it is judged as before.
- Matched by an ignore file the TIP commits. A removal that says nothing about keeping the file out
  of git is what the rules exist to catch.

Only committed rules count. They are evaluated in a throwaway repo built from the tip's ignore blobs
(`git ls-tree` for the root file and every file under the agents dir, then `git check-ignore -v -z
--stdin`, with every GIT_* variable left out of the environment). `.git/info/exclude`, a global
excludes file and an uncommitted `.gitignore` are properties of one box: a verdict that read them
would change with the box that scanned, and a box could silence the alarm for itself (rb-2749).
`-v` names the rule and also prints a negated rule that matched, which leaves the path NOT ignored,
so those rows are dropped.

The probe fails toward the alarm, because a silent suppression is the dangerous direction of this
change (guard-2443). When any step cannot run (git fails, the revision does not resolve, check-ignore
errors) nothing is retired, the removal is judged as a regression as it was before, and a WARN line says
the retirement check could not run. The revision check carries its own positive control: the first name
sent to `cat-file --batch-check` is the root tree of the revision, which always exists, so a revision
that did not resolve (every path would read absent, guard-1420) raises instead of answering. What is
retired is never silent: the output gains one line with the count and the rules that retired paths, so
a rule broader than intended shows as a count nobody expected.

What the scan cannot see is whether the store of record holds the rows. That is the coverage line of
`mirror-health.sh --agent-stores`, and it has to read AGREE for every store before the untracking
commit lands. The scan only stops mistaking a retirement for a loss.

Cost: one `cat-file --batch-check` per scanned commit, and for a commit that removed paths the tip also
lacks, one more plus a throwaway repo. Both batch over every path, because the commit that untracks every
journal day names thousands (`test_untracking_many_days_costs_a_fixed_number_of_git_calls` pins the call
count). The watched paths are not ignored today, so the code retires nothing until that commit lands.

## Replay (2026-10-19, `uname -r` 6.8.0-142-generic)

Window 2026-09-19T13:00:38Z to `ad01793f9b`; 3,065 non-merge candidate commits, all
scanned; 2,765 index and 2,548 journal sections; 5,676,806 rows parsed, none without an
id; no warnings. Result: **9 fires, 0 false.** Seven are index commits (young ids lost
7, archived ids back 2, counters backward 7) and two are journal day files, both in the
2026-10-15 commit. They form 3 events by overlapping lost-id sets (12, 197 and 7 ids).
Each index commit also rolled 144 to 389 rows' counters back, and none has a subject or
goal describing a removal: 3 launcher pre-launch commits, 3 iteration-push self-heal
commits and 1 session commit. Set aside by the floor: 4 commits, 296 old rows.

"0 false" is in-sample: the floor was chosen after the first replay showed the split
sweeps, from the sweep's own constant rather than from a fit, but the same 30 days that
showed the problem also grade the fix. The figure that matters accrues in operation.

Two things the first replay got wrong, both fixed: `git log -- <pathspec>` simplifies
history, so a stale commit that a later merge resolved away was skipped (`--no-merges`
does not turn that off; `--full-history` does; 3 more commits of known events
surfaced), and the "8 of 8 real" adjudication above.

## Limits

- Merge commits are not examined. A loss made inside a merge result is invisible; a
  stale commit reaches a merge as a side-branch commit and is found there.
- Only `<agents>/<a>/experience.jsonl` (with its archive) and journal day files. The
  queues, pipeline and the other governed stores are not covered.
- An id that vanishes from the ARCHIVE while absent from the live index is not flagged,
  and rows lost by a sweep that deletes to nowhere (guard-6655) need their own
  pre-run enumeration.
- A stale copy of only old rows with no counter rollback is counted, not fired.
- A removal is retired only by the tip's committed ignore rules. A store removed from git and never
  ignored, or ignored only by a rule one box holds, still fires; and a rule broader than intended
  retires whatever it matches, visible only as the count in the retired line.
- The scan runs where `iteration-push.sh` runs and sees what that clone has fetched.
- A call that exits before the integrate (this session's own suite holds the tree lock, a
  detached HEAD, no upstream ref) does not scan; the next call's `watermark..HEAD` range
  covers what it skipped.

## Reproduce

```
git fetch origin
python3 core/scripts/store_regression_check.py --base 507ef47e2cc6a8f60c9ca72e03b0c64bb149fe94 \
    --tip ad01793f9b --since 2026-09-19T13:00:38Z --max-commits 100000 --time-budget 3300 --json
```

About 6 minutes. The adjudication scripts and both replay outputs are in
`audit-reports/g-115-12657/` of the world store.

## Cross-references

- `core/config/conventions/governed-store-write-classes.md` — why no handler can cover
  `experience.jsonl`
- `.claude/skills/worker-loop/SKILL.md` Phase -0.3 — the response to the directive
- guard-6555 (no commit refusal), guard-6655 (a lane that deletes to nowhere), rb-11749
  (the window shorter than the cadence)
- `core/scripts/tests/test_store_regression_check.py` and the `store_regression_scan`
  cases in `core/scripts/tests/test_iteration_push.py`
- g-115-16885 (`audit-reports/g-115-16885/` in the world store) — the move of the agent stores out
  of git that this section's retirement handling serves; `mirror-health.sh --agent-stores` is its
  coverage check
