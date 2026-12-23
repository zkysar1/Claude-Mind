# History Purge Convention

How a path is taken out of this repository's git history, and how every clone
follows by itself. Load via `load-conventions.sh history-purge`.

## When a purge is the remedy

A path has to leave HISTORY, not only the newest tree, when a hosted mirror
refuses every push whose history holds an object over its size limit, or when
something that must not be kept was committed. Deleting the file in a later
commit fixes neither: the object stays in every commit between the one that
added it and the one that deleted it.

Prevention comes first and is not this convention: the staged-size gate
(`check-staged-blob-size.py`), the commit sweep's oversize filter in
`iteration-commit.sh`, and the remote's own receive hook.

## The parts

| Part | Role |
|---|---|
| `core/scripts/git-history-purge.py` | Writes a TWIN of each commit that is, or descends from, the commit that added the path: the same bytes, the tree without the path, each parent replaced by its twin. Moves every ref that held the commit in one all-or-none transaction. No other commit id changes. |
| `core/scripts/git-history-purge.sh` | The wrapper for a live checkout: refuses while another Body holds the tree lock, holds the commit sweep's lock, retries a lost ref race. |
| `core/config/history-purges.tsv` | The list of purges made to THIS repository: `<commit that added the path><TAB><path>[<TAB><path>...]`. One line per purge, written once. |
| `core/scripts/history-purge-check.sh` | Reads the list from the fetched remote ref and migrates this clone when the proof below holds. |
| `core/scripts/iteration-push.sh` | Calls the check once per run, after its fetches and before any fast-forward, merge or push. Seat publishes never call it: they move no HEAD. |
| `core/scripts/worker-own-merge.sh` | `start` calls the check right after its fetch, before it takes the tree lock and before its merge. The check answers PENDING for a lock this session holds (its own suite running), so the script's own lock must not exist yet. |

## Why no id map is carried

The twin of a commit depends only on that commit and the paths. The remote and
every clone therefore write the same new ids on their own, in any order. A
clone's unpushed commits get twins that descend from the remote's new tip, so
its next push is a fast-forward, and its uncommitted work stays where it is.

## A clone copies a purge, it never starts one

The list is an ordinary tracked file, so a line alone must move nothing. The
check acts on a line only when all three hold:

1. this clone has the commit, and one of its refs or worktree HEADs descends from it;
2. the remote ref (`origin/main`) does not descend from it;
3. the remote ref holds the commit's twin (`--require-twin-on`, exit 6 when not).

So the line is committed BEFORE the purge is run: until the remote is
rewritten, test 2 fails and every clone stays silent. The twin is fixed by the
commit and the paths, so test 3 proves the remote made this exact purge.

## Running a purge, in order

1. **Archive first** (`.claude/rules/archive-before-delete.md`): a copy of
   every ref of the remote, outside the repository, proven by a restore FROM
   THE ARCHIVED COPY that reads back a commit count and a tip id, with a
   RECEIPT beside it.
2. **Add the line** to `core/config/history-purges.tsv` and let it reach the
   clones the normal way. The same sync brings them the scripts above.
3. **Check that every clone carries the scripts**, before anything is held. A
   clone without them cannot migrate itself: its next sync merges the old line
   into the new one, which joins them back unless the remote fences the old
   commit (step 6) and refuses the push. On the remote host, for each
   `refs/hosts/<box>` (the tip that box last pushed) run
   `git merge-base --is-ancestor <commit> <tip>`, where `<commit>` is the commit
   that added `core/scripts/history-purge-check.sh` (find it with
   `git log --diff-filter=A`); exit 0 means the box has the scripts. Run the
   test first against a ref known to hold that commit (it must say yes) and one
   known not to (it must say no). Name every box that fails and every box with
   no ref there, and bring each up to date before the hold: the hand path under
   Limits needs the script already in place.
4. **Hold pushes to the remote**, then run on it
   `git-history-purge.sh --repo <bare repository> --bad <commit> --path <path> --map-out <file> --apply`.
   Without `--apply` the same command only plans. Keep the map file with the archive.
5. **Verify on the remote**: `git for-each-ref --contains <commit>` prints
   nothing, and the main ref holds the twin. Then lift the hold.
6. **Fence the old commit** where the remote has a receive hook, so a clone
   that has not migrated is refused with the command to run, never joined back.
7. **Clones follow** at their next sync. A clone is done when none of its refs
   holds the commit; sweep the fleet for that before calling the purge finished.

The hold, the fence and any mirror are deployment plumbing: their commands
live in the domain's own conventions.

## What the check prints and returns

Nothing when there is nothing to do. Every line starts `history-purge:`.

| Line | Exit | Meaning |
|---|---|---|
| `migrated: ...` | 0 | refs, index and files moved to the new line; the path is gone from the working tree |
| `dry-run: ...` | 0 | `--dry-run`: what a real run would migrate |
| `WARN: ... not a purge that remote made` | 0 | test 3 failed; nothing changed |
| `WARN: ... cannot be applied as written`, `WARN: ... ignored` | 0 | a line that cannot be read or run; nothing changed |
| `PENDING: ...` | 10 | a proven purge could not be applied now: an operation in progress, a held lock, this session's own suite |

On exit 10 `iteration-push.sh` ends its run before any merge or push and tries
again at the next one; `worker-own-merge.sh start` refuses with rc 1 and merges
nothing. A merge made between the old line and the new one would join them; the
tool folds such a merge back at the next migration.

## Commit ids recorded before a purge

Ids of purged-range commits already written into goals, notes and logs are
not rewritten. No ref holds an old id after a purge, so a lookup that asks
whether a remote branch contains it answers no for work that shipped.
`core/scripts/_purge_twin.py` gives the lookups the two answers they need,
one for each window a purge opens:

- **After a clone migrated.** `<git common dir>/history-purged/<commit>.map`
  (`old new` per line, written by the check itself) turns a cited id, whole
  or the 7+ character prefix a note quotes, into the id it became.
  `commit-reachability.py` asks about the twin and answers
  `LANDED_REWRITTEN_SHA` when the twin is on the target ref;
  `completed-not-committed-sweep.py` rewrites each cited sha to its twin
  before it probes. A clone that never held the old commit has no line for it
  and answers as it did before.
- **Between the remote's purge and a clone's migration.** The target ref holds
  the new line and the clone's refs the old one, so every old id reads "not on
  the target". `purge_pending()` (the check's `--dry-run`) says so. While it
  does, `commit-reachability.py` answers INCONCLUSIVE for an id that is not
  an ancestor of the target, and the sweep stops with `skipped` and scans
  nothing. `iteration-push.sh` migrates the clone and the next run answers.

There is no id map in the repository and none to keep: each clone writes its
own at the moment it migrates. The commit ids the push script keeps under the
git dir (scan watermarks, publish markers) are moved by the check itself. The
map file kept with the archive carries the same pairs for any other reader.

## Limits

- `refs/stash`, annotated tags and symbolic refs are reported and left alone.
- A shallow clone is refused: clone it again.
- A clone that never runs the push script migrates by hand:
  `git fetch origin`, then `bash core/scripts/history-purge-check.sh`.
- A clone that does not carry the scripts (it last synced before they landed,
  and step 3 did not reach it) runs them from a scratch copy. Do not pull
  first: the pull merges the old line into the new one, and where the two
  conflict it stops part-way, so the check answers PENDING (an operation in
  progress) until that merge is undone (a dry run on one such clone named 9
  conflicted paths). Instead:
  1. `git fetch origin`.
  2. Copy `history-purge-check.sh`, `git-history-purge.sh` and
     `git-history-purge.py` out of the fetched ref
     (`git show origin/main:core/scripts/history-purge-check.sh > <dir>/history-purge-check.sh`,
     and the same for the other two) into a directory the migration leaves
     alone: outside the clone, or an ignored path in it. Check each copy:
     `git hash-object <copy>` must print the same id as
     `git rev-parse origin/main:<its path>`.
  3. Put the clone's own `_python_launcher.sh` beside them (the wrapper
     sources it). Do not copy `tree-lock.sh`: the lock test uses the clone's
     own `core/scripts/tree-lock.sh`, which has its `_paths.sh` beside it.
  4. `bash <dir>/history-purge-check.sh --repo <clone> --dry-run`, then the
     same without `--dry-run` once it says it would migrate. `--repo` is
     required: without it the check takes the directory two levels above
     its own, which is not the clone.
  5. Sync as usual: the clone now holds the new line and gets the scripts
     from it.
  Three clones migrated this way on 2026-12-19 (g-378-19263, g-378-19402).
- A purge deletes no object. The old ones go when each repository next collects
  garbage, so right after a purge the archive is not yet the only copy.
- The list names one repository's commits, so it is deployment data: a
  framework plant does not ship it (`seed-manifest.yaml`) and leaves a
  destination's own in place (`_seed_engine._DEPLOYMENT_LOCAL_FILES`).

## Tests

`core/scripts/tests/test_git_history_purge.py`,
`test_history_purge_check.py`, `test_iteration_push_history_purge.py`,
`test_purge_twin.py`, `test_worker_own_merge_history_purge.py`.
