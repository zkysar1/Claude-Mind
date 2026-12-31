# Rationale: the pre-merge verification (`worker-ref-consume.sh --drain --verify`)

Referenced from `core/scripts/worker_ref_drain_verify.py` and the header of
`core/scripts/worker-ref-consume.sh`. Why the verification slice of the one-invocation carrier drain
(g-306-506, unit a, part a1) tests a SNAPSHOT of the plan's tree, runs one process per tree, runs a
control only when the first run is red, and refuses to call anything it did not measure clean.

## Why test the planned tree before any merge

The plan names the tree to verify (`planned.tree`, the chained preview of the cleared tips) and the
landing check later proves HEAD holds exactly that tree, so one verified tree certifies every tip inside
it (`worker-ref-drain-plan.md`). The step between them was the reader's. Done after the merge commit it
has already deployed daemon-surface code (rb-12102, the ordering error the plan was built to remove), and
done on the live tree it needs HEAD to stand still while peers and the loop's own merge move it. The
verification therefore runs on a copy of the TREE the plan will commit, built from the object store, and
touches neither HEAD, the index nor the working tree.

## Why a snapshot, and why `git archive` of the code paths only

`git archive <tree> -- core .claude mind_api CLAUDE.md conftest.py pytest.ini` is streamed into
`tarfile` (data filter) under a `mkdtemp` directory outside the repository. It creates no worktree metadata
(a pinned worktree on a box with a live daemon was measured worse than the contention it avoids, guard-6394),
needs no lock, and leaves nothing behind on any exit the process survives to clean up after: a return, an
exception, or SIGINT / SIGTERM / SIGHUP, which are caught, kill the pytest process group (the child runs in
its own session, so a kill of the verifier alone would not reach it) and remove the snapshot before the exit
4 of a fault. SIGKILL cannot be caught. A background-task limit killed one verifier mid-run that way and left a
221 MB snapshot holding both trees; no process outlived it (measured, `proc-match` after the kill). The
remover refuses a path whose name or parent is not its own `mkdtemp` result (guard-4770). The paths are the plan's own
`CODE_PATHS`, imported rather than copied, so the plan, the landing check and this step cannot disagree
about what counts as code. Two controls from the procedure that preceded this (rb-11605) are pinned as
tests: the snapshot's `.git` is its own, and the process under test imports the snapshot and not the live tree.

The archive stream is read to its end after `tarfile` stops. `tarfile` ends at the end-of-archive block and,
when that block straddles a 10240-byte record boundary, leaves the padding record unread; closing the pipe on
a `git archive` that has not written it yet kills git with SIGPIPE (exit -13), which read as
`snapshot-failed`. That was a race, not a rule: 6 of 200 loaded runs of one fixture failed this way, and the
same test was red in two mutation matrices before the cause was found. A git shim that keeps writing after
the real archive makes it certain, and is pinned as a test.

## Why the snapshot is a repository of its own

Some of the code under test asks git about itself. `_composite_layout_guard.py` proves a composite layout
with the committed blobs of its own files, so in a bare extract every composite write fell back to whole
files: 175 composite tests were red on both arms of one drain on 2026-12-26, two new ones read as new reds
and one looped until the run was killed (g-306-913, g-306-284 occ562). So each extract is made a one-commit
repository: `git init` with an empty template and an empty global config, `add --all --force`, one commit,
no background repack. It has no remote, no alternates and no worktree link, so it shares nothing with the
repository being verified (a local clone or a pinned worktree would have), and its HEAD holds what the arm
runs. The add and the commit name `--git-dir`, so a failed `init` cannot fall through to a repository
above the snapshot (guard-1276). An extract that cannot become one is `snapshot-failed`, never a run. It
has no `origin/main`: code that prefers that ref reads HEAD. Measured on the change itself: the composite
test files read 79 red and the looping test did not end in 120 s without the repository, and with it they
read 963 passed, 435 skipped, the same as in a checkout (g-306-913).

## Why one pytest process per tree, over a list built from the snapshot's own selection

A blast list is the test files that reach a changed module, plus every test file the merge adds or
modifies. The first half is `run-scoped-suite.py --list-only --json --changed <non-test paths>` RUN FROM THE
SNAPSHOT, so the mapping used is the mapping of the code being verified and the tier that already owns
"which tests reach this change" is not re-implemented. The second half exists because a test the merge
adds reaches nothing through that mapping and is exactly the file most likely to be red. Changed source
that no test reaches (`unmapped_files`) is not dropped silently: it is `uncovered-changes`, UNMEASURED.

A DELETED source is the exception, because it has no content left to test. What its removal can break
is a file that still names it, so the runner's `find_referrers` reads the planned tree for its path, its
file name and, for a module, its import and load forms. No referrer means there is nothing to test; any
referrer, or a scan that read no file, keeps the verdict UNMEASURED and names the places.

One process, not one per file, because a big single-process run has its own red population from test
order: 52 reds in a 426-file run against 11 when its nine red files ran alone, 50 of the 52 present
without the tip (rb-13283). A per-file run would be green where the real run is not, and the control
below only makes sense against the same process shape.

## Why the control runs only when the planned tree is red, and on the SAME list

A red on the merged tree is the merge's only if it is not red without the merge. The control is the same
file list on a snapshot of `planned.pre`, and the two red sets are compared as ID SETS in both directions
(rb-13283, rb-13159): new = planned minus pre (blocks), standing = both (counted), fixed = pre minus planned
(reported). Equal COUNTS prove nothing (rb-13159). A green planned tree has no red to attribute, so the
control, which doubles the cost, is not paid for it. A file the merge adds has no counterpart in the pre
snapshot, so its reds are new by construction and it is left out of the control list.

Both runs' red counts are reconciled against the ids pytest lists before any set is trusted: the
summary's failed plus error count must equal the distinct `FAILED` nodes, the `ERROR` lines and the
`SUBFAILED` parents not already failed. A grep for `FAILED` misses subtest failures and reads a short list
as a clean one (rb-13159). A count the ids do not account for is `red-ids-unreconciled`, UNMEASURED.
The ids are read from the short test summary section only, after the LAST `short test summary info` header.
A failed test's captured stdout and log sections come first, and a logger's `ERROR` record starts with
`ERROR    ` like a summary row: on real pytest output, one failing test with a logged error and a printed
`FAILED ...` line listed 3 reds against a count of 1 when the whole text was read. A text with no header lists
no id, so a red count stays unreconciled and is never read as a green.
The `SUBFAILED` branch is written from rb-13159's description and has only unit coverage on strings: the
plugin that prints those lines is not installed on this box, so it has not met real output.

## Why standing reds never block, and what keeps that from hiding a blind run

A red that is red on both trees is not the merge's, and blocking on it would make the tool refuse every
merge on a box that carries an owned pre-existing red. It is counted and shown in the verdict line instead.
Two things keep that honest. If NO test passed on the red planned tree, an environment that fails
everything fails both trees identically, so a red-on-both proves nothing: that is `no-test-passed`,
UNMEASURED. And a snapshot-only comparison can mislabel in both directions: of five reds identical on the
pre and post snapshots, three were green in the live tree (rb-13235), and a bare snapshot added 17 reds that
are green live once `daemon.port` was copied in (rb-13159). So a `new-reds` STOP says to run the named
test once in the live tree before believing it, and a CLEAN does not claim the standing set is
repository-wide red. The live-tree differential that would settle it is the next slice (g-306-579).

## Why the run is hermetic, and what it deliberately leaves alone

The child environment drops the storage endpoint names (a mock-based storage test does not intercept a
custom endpoint, so a shell that carries them sends fake-credential calls to the real service and reads red,
rb-12820), `PYTHONPATH` (it would let the snapshot import the LIVE tree, rb-11605) and `PYTEST_ADDOPTS`
(it would change the selection and the summary format this parses). It pins `STORAGE_BACKEND=local`
(guard-955), `PYTHONUNBUFFERED`, and `PROJECT_ROOT` to the snapshot, because an exported root makes a
script that defaults it re-load the live `_paths.sh` (guard-2334, second-order variant). It drops every
`GIT_*` variable of the caller and sets `GIT_CEILING_DIRECTORIES` to the temp dir: an inherited `GIT_DIR`
would send an arm's git to another repository, and a `TMPDIR` inside a repository would let a test's git
walk up into it from its own temp directory (rb-12602). It selects
`-m "not daemon_integration"` once, because a second `-m` silently replaces the first.

`agents/<agent>/local-paths.conf` is gitignored and without it every path-touching test dies at
resolution (guard-5253); it is copied, and when it cannot be, the verdict text says so. `daemon.port` is
NOT copied. The same file was measured both ways: copying it into a worktree removed failures, and copying
it into a bare snapshot added 17 (guard-5253, rb-13159). A snapshot that cannot reach the live daemon
cannot write through it, and daemon-needing tests then fail identically on both trees, which the standing
set absorbs. Also left alone, on purpose: `MIND_WORLD` and `MIND_META`. Both test trees' conftests pop
them at import, and no failure has been measured on this path to justify a wider drop. The snapshot reads
the same world the live suite reads through the copied conf, which is the exposure `run-scoped-suite.sh`
already has.

A repository with a `.mind-data/` storage root is the third instance in guard-5253: the snapshot has no such
root, so tests that read the world or meta resolve differently and an empty meta fails every goal-selector
import on both trees. The module records `snapshot.mind_data_in_repo` and prints one line. It does not copy
the root (257 MB on the box that measured it, and a copy a test can write into is a risk to decide, not a
default) and it does not change the verdict.

## Why everything unmeasured is UNMEASURED, and why a fault exits 4

CLEAN requires a complete, non-empty, consistent measurement on every path. Each way a run can fail to prove
anything has its own reason code: plan unusable or older than HEAD, nothing planned, nothing to verify,
snapshot or selection failed, nothing selected, blast list too wide (default 450 files, a change that wide
wants the full suite), timeout, no summary line, zero tests, pytest aborted, summary and exit code
disagreeing, reds not reconciled, a control that could not run, HEAD moving during the run. The strongest
reason decides (STOP over UNMEASURED over CLEAN). A reason list rather than a first-failure return means a
STOP is never masked by a later UNMEASURED and an UNMEASURED never hides a STOP. The plan's HEAD must equal the
repository's HEAD at the start and at the end: the control and the diff describe the plan's HEAD, not whatever
HEAD has become.

Exit codes follow the sibling `--post` contract: 0 CLEAN, 1 STOP, 2 UNMEASURED, 4 a refusal or an internal
fault. A refusal is 4, never 1, because 1 means "measured red, do not merge" and a missing flag must not
read as a measurement. An unexpected exception prints `drain verify FAULT: an internal error, NOT a verdict`
and exits 4 with nothing on stdout.

## What this slice does not do

- No live-tree differential and no red attribution (g-306-579): a `new-reds` STOP still owes one live run of
  the named tests. No control for a file the merge adds. No filter for a changed file whose AST is identical.
- Runs are sequential. There is no xdist on this box, and the scoped tier has the same 3000 s bound
  (g-306-840 raised it from 1800: the occ552 payload measured 2398 s per arm at load average 12–22, so
  1800 s cut both arms with no verdict; 3000 s carries ~25% margin and stays under the drain claim's
  3900 s staleness window). Override per run with `WORKER_REF_VERIFY_TIMEOUT_S`.
- A test with a hard-coded absolute live path cannot be seen by a snapshot; daemon-dependent tests are
  blind on both trees. `.mind-data` is signalled, not carried.
- argv holds the whole file list: a Windows command line limit is untested here.
- Measured at scale (a real payload on a loaded box, 20 cores): a plan of 55 changed paths (37 source, 18
  test) selected a 338-file blast list of the repository's 1900 test files. With a 480 s cap (load average
  about 25) the planned-tree run ended UNMEASURED `run-timeout`, exit 2, with no snapshot left behind. With
  the cap raised (load average 12 to 22) that one process ran the 338 files in 1095 s (0:18:15): 7453 passed,
  39 failed, 6 skipped, 0 errors. The 39 failed ids the parser listed (10 files, 29 of them in
  `test_promote.py`) equal the 39 the summary counts, so the reconciliation held on real output. That probe
  stubbed the control, so its 39 reds are unclassified and its CLEAN verdict is not evidence. The control at
  this size has not been run (rb-13283 timed one at 22 min); a red planned tree on a payload this size
  therefore costs about twice the 18 min (inferred from the control being the same list on a second snapshot).
- `_run`, `_kill_tree` and `hermetic_env` duplicate unit (c)'s `worker_ref_drain_post.py` (on its own carrier
  ref, not yet in main). Fold them into one module when both have landed.

## Cross-references

- `worker-ref-drain-plan.md` — the plan whose `planned.pre` and `planned.tree` this reads, and the landing
  check that proves HEAD holds the verified tree.
- rb-13283, rb-13235, rb-13159, rb-11605 — the snapshot, same-list control and id-set procedure, and where it
  mislabels. guard-5253, guard-6394, guard-2334 — the environment a snapshot does and does not inherit.
- `core/scripts/worker_ref_drain_verify.py`; `core/scripts/tests/test_worker_ref_drain_verify.py`.
