# Rationale: The Post-Merge Checks of the Carrier Drain

Referenced from `core/scripts/worker_ref_drain_post.py` and the `--post` mode of
`core/scripts/worker-ref-consume.sh`. Why the checks that follow the merges are one module that runs
all of them, reads each tool's exit code together with evidence the tool looked, and keeps its own
refusals off the verdict codes. Sibling of `worker-ref-drain-plan.md` (the read-only plan and the
landing check).

## Why every check runs, and the strongest reason decides

The hand protocol runs these checks one after another and the reader judges after each. A mechanized
run that stopped at the first red would hand the reader one finding and leave the other four to be run
by hand. Measured 2026-10-31 on one fleet box (kernel 6.8.0-142-generic), against the real tools over a
435-commit range: the record audit took about 3 s, the scoped suite 91.0 s for 24 selected test files,
the touched tests 9 files and 464 passed, the leak check about 6 s, the whole run 3 min 20 s. Running
all of them costs one pass of the longest tool, and what the reader needs at a STOP is the whole
picture: a record loss and a leak finding on one merge are two decisions, not one.

Each reason carries a verdict and the strongest decides (STOP over UNMEASURED over CLEAN), the ranking
the landing check uses. Every reason is listed (guard-3644), so a strong reason cannot hide a second one.

## Why a tool's exit code is read with evidence that it looked

An exit 0 says the tool ran, not that it read what the check is about (guard-5126), and an exit 1 from
a script that can crash is byte-identical to a finding (guard-5430). So each CLEAN needs positive
evidence and each STOP needs the tool's own marker:

- the record audit must report at least one clean store file. A box with no tracked handler files
  audits zero and exits 0; the real run audited 35 store files, 22 clean and 13 not audited because
  they are not JSONL;
- the scoped runner's exit code must agree with the verdict in its JSON. The two disagreeing means
  neither is trusted;
- the leak check must print its `CLEAN:` line, and an exit 1 counts as a finding only with the footer
  it prints just before that exit. The script runs under `set -e`, so an aborted run exits non-zero
  without a finding; whether a given abort exits 1 was not measured, and the footer makes it irrelevant.

Without the evidence the check is UNMEASURED. UNMEASURED is neither a pass nor a finding: it stops the
drain like a STOP does, and tells the reader that the thing to do is run the tool, not read a result.

## Why 4 sits outside the verdict range

A wrapper's own failures collide with a verdict-bearing exit contract (guard-5093): Python exits 2 for
a script it cannot find and for an argparse error, and 1 for an uncaught exception. So the shell
wrapper checks that its module exists and exits 4 if not, the module turns its own usage errors and
internal faults into 4, and `--post` exits 4 for every refusal. Exit 0 is the only code that lets the
drain go on, so a collision in either direction costs a halt and never a false go.

The residue is stated in the module docstring: an import-time crash (a syntax error in the module
itself) exits 1 with a traceback and no `drain post-merge:` line. A single check that raises does not
discard the others. It becomes UNMEASURED `check-fault` and the run continues, because that check did
not measure; the 4 is for faults outside any check.

## Why the touched tests run in addition to the scoped suite

Until 2026-12-24 the scoped runner mapped only from changed SOURCE files to the tests that reference
them. A test file nothing else changed was selected by nothing: one the merge added for a module
outside the diff, or one it modified for unchanged code. It runs a changed test file itself now, but
is silent about one whose tests all carry the `daemon_integration` mark, so nothing of it ran. This
check names such a file. The g-306-284 record's own
correction (occurrence 129) names the verification as "the test files the merge ADDED, plus direct
coverage of every module it CHANGED". The scoped suite is the second half; the first half is run
directly. Modified files are included because the blind spot is the same for them. The filter is
pytest's own default pattern (`test_*.py`, `*_test.py`).

A touched file that collects no test (a main()-style file, or every test deselected by
`-m "not daemon_integration"`) is UNMEASURED and named with the command that does run it. It is not
delegated to the invisible-suites runner: that belongs to the scoped runner.

Two pytest flags carry reasoning. `-o addopts=` clears the repo's `addopts = -q`: with the module's own
`-q` it becomes `-qq`, which prints per-file counts instead of node ids and drops the passed count the
check reads (guard-3930, rb-12311). `-p no:cacheprovider` keeps the run from writing a cache into the
repository.

## Why the test runs get a hermetic environment

A reducer shell that carries the storage endpoint, bucket and table names sends the requests of
mocked-service tests to the real service, where fake credentials are refused: the tests read red and
are not (rb-12820). Both test runs get `STORAGE_BACKEND=local` and those four names removed. The record
audit, the leak check and the health read keep the caller's environment, because they read the world
and do not run tests against it.

## Why the served-head check is last, asks the predicate, and needs two reads

The question is whether the daemon serves code that is current for HEAD, not whether its sha equals
HEAD. Measured 2026-10-31 on one fleet box: the live daemon served `010a9fb5f0` while HEAD was `846bf87575`,
three commits ahead, and `mind-api-code-changed.sh 010a9fb5f0` exited 1, meaning the daemon's code
surface had not changed. The daemon was current; a sha comparison would have stopped a healthy box. The
predicate is the one the daemon's own staleness check uses (`_runtime.sh` `rt_check_staleness`), so
the two cannot disagree about the boundary. It fails toward restart, so an unresolvable served sha
reads stale, and an exit other than 0 or 1 reads unreadable.

When the surface did not change since the plan's HEAD the check is N/A and the daemon is not asked:
nothing it loads changed, so an unreadable daemon is irrelevant.

It runs last because a merge that changes the daemon surface schedules the daemon's restart into
whatever runs next (guard-7958; it corrected guard-5882, which read every HEAD move as one); the
earlier checks give the recycle time to land. It takes two consecutive
fresh reads and polls up to 30 s because the post-merge hook recycles detached (kill, respawn, up to
10 s readiness), and a single read in that window is no verdict in either direction (guard-2264).

A daemon that stays stale for the whole wait is a STOP naming both shas. The text says what was
observed and what it does not establish: whether the restart ran, was refused by the 60 s minimum
interval between recycles (g-115-3426), or failed (rb-7302).

## Why HEAD moving voids the run

A long gate is a race window on a multi-body fleet (guard-5883), and a pull moves HEAD for reasons
that are not the reader's. The module reads HEAD before and after; if it moved, the verdicts do not
describe one tree and the run is UNMEASURED `head-moved`.

## What it does not do

It merges, commits, pushes, retires and recycles nothing, and writes no repository file. The tools it
runs keep their own side effects: the scoped suite writes its log under the temp dir and the leak
check logs its gate firing, as when run by hand. It does not attribute a red: `run-scoped-suite.sh
--triage` and the pre-merge control of rb-10266 stay the reader's. It does not run the landing check;
the two answer different questions and run separately. The `git diff --summary` read for mode-change
rows (rb-100089) is not part of it, because the g-306-284 protocol text does not name it.

## Cross-references

- `worker-ref-drain-plan.md` — the plan and the landing check this follows
- rb-12820 — the three artifacts a merge verification shows and the environment names to remove
- guard-5126, guard-5430, guard-5093 — exit codes read with evidence; a verdict code is not a crash
  code; a wrapper's failure codes must stay outside the verdict range
- guard-7958, guard-2264, rb-7302 — the restart a merge schedules; one read is no verdict; do not
  narrate a cause the check did not establish
- guard-5883 — a long gate is a race window
- `core/scripts/tests/test_worker_ref_drain_post.py` — the pins; 35 mutations over its decision points
  were each killed (2026-10-31), and the proof found three defects in the tests themselves: a timeout
  test that could not tell a killed child from one that exited on its own, an `addopts` guard no
  fixture exercised, and a record-audit clause no test reached
