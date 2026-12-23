# Rationale: Run Full Suite After Deep Code Closure

Referenced from `.claude/rules/run-full-suite-after-deep-code.md`. Holds the
incidents and measurements behind that rule's imperatives. They were moved out of
the rule on 2026-09-24 (g-353-118, hot-path diet) so that the rule carries only
what a reader needs at the moment of use. **Nothing here is a new instruction.**
Every imperative stayed in the rule, and the rule is authoritative where the two
differ. Dated per-run records (box, kernel, chunk rung, VERDICT, TOTAL) live in a
third place, `world/readings/run-full-suite-baselines.md`.

The text below is the rule's prose as it stood at extraction (git blob
`e0798b5d33b6` at commit `355f4d5a2907`, 43,623 B). It is kept verbatim where
possible, so a reader can check any condensed sentence in the rule against its
source (`git show e0798b5d33b6`).

## Why the rule is path-scoped (the hook it depends on)

Path-scoped (g-115-6469). At 37 KB this was the single largest item in the
fixed per-turn preamble — 12% of all rule bytes — paid by every agent on every
turn whether or not it would ever run a suite. The globs are this rule's own
Scope section: it applies when a deep goal TOUCHED production code, and those
are the surfaces.

SCOPING THIS ONE WOULD HAVE BEEN A REGRESSION ON ITS OWN, and that is the part
to understand before touching it. A path-scoped rule loads when a matching file
is touched and is NOT re-injected after a compaction. The moment this rule
matters most is the CLOSURE — which can land in a turn after an autocompact,
with the rule absent and "all tests pass" about to be written. Scoping alone
would have removed the rule from exactly the turn it exists to govern.

So it is scoped only because the imperative now has a second carrier that does
not depend on the preamble at all: core/scripts/full-suite-imperative-gate.{sh,py}
is a PreToolUse[Bash] hook that fires on the COMMAND (pytest / run-full-suite /
gradlew) and delivers the five behavioural heads — VERDICT-first,
GENUINE-can-be-false, the ladder is a retry protocol, never pipe the runner,
CLEAN scopes to the pytest chunks only — plus the guard-955
STORAGE_BACKEND=local requirement. Verified firing live in-session, not merely
unit-tested.

Since 2026-12-19 (g-306-795) the five heads go out when the runner itself
starts. A pytest that is not the runner prints no VERDICT line, so it gets one
line of 363 characters: the STORAGE_BACKEND=local pin, the daemon marker, no
pipe, and that a targeted run pays no closure claim. That last clause is the one
the scoping argument above needs at a closure. Before the change every pytest got
the whole 8,142-character block: three targeted runs in one session put it in
context three times.

IF THAT HOOK IS EVER REMOVED OR DISABLED, UNSCOPE THIS RULE IN THE SAME CHANGE.
The two are one mechanism. Pinned by test_full_suite_imperative_gate.py, which
asserts the hook is registered in .claude/settings.json — a gate nothing calls is
indistinguishable from one that always passes (guard-1943). See
core/config/conventions/rules-loading.md.

## The canonical incident (g-115-744 / g-115-746, 2026-05-14)

A deep code goal modified production logic (`Math.max(b, raw)` zero-clamp), the
targeted new test for the change passed, and the closure narrated "All tests
pass." A separate existing test (`testSymmetry`) was actually broken by the
change — it would have caught that `Math.max(b, raw)` was too aggressive, and the
correct fix was a conditional (`if raw < 0: raw = b`). The regression shipped
because the closure trusted targeted-only test results.

## Why the ENVIRONMENT axis exists (guard-1515, g-335-264)

Measured (g-335-264): a deep change added a pre-dispatch guard reading
`System.getenv` for two API keys. The FULL Gradle suite ran — 4523 passed, 0
failed, BUILD SUCCESSFUL — and it pushed (96d8cbf). Two test classes point the
service at a local stub and need no real credential, but the guard runs before
dispatch regardless, so with those vars UNSET they fail. The author's box had a
populated key, so the suite was green; CI does not, so CI would have been red.
The regression broke 6 tests and was caught minutes later by an unrelated spark
(83d9c8f), not by the rule.

Second measurement (g-374-1192, 2026-11-06; the box identity is in the g-374-1192 row
of `world/readings/run-full-suite-baselines.md`): the independent review of PR 822
re-ran the full Gradle suite with
`OPENAI_API_KEY` and `GROQ_API_KEY` removed from the child environment, using the
rule's own example, a bare `./gradlew test --no-daemon`, straight after a run with
the keys present. It printed `BUILD SUCCESSFUL in 21s` and `7 up-to-date` with
rc 0: Gradle does not count the environment as a task input, so `:test` was
skipped and the run said nothing about the environment axis, exactly as green as a
real pass. The example became `./gradlew cleanTest test --no-daemon`: 5m 18s,
7,430 tests, 0 failures, 0 errors, 1 skipped over 1,036 result files. The existing
guards (guard-2621, guard-3933, rb-100099) cover the up-to-date skip in general;
none connected it to the one run this axis asks for, which is the run most likely
to follow an identical-input run. The no-op log and the other run logs are named
in that ledger row.

## Why there are two tiers (g-115-9602, 2026-09-10)

The rule never said the only way to pay is the ~187-minute full run, and that
reading had been stopping agents for hours. USER DIRECTIVE, verbatim: *"We need
it much smaller, and self serve for each agent. WE cannot have each of our agents
pausing for 4 hours after each deep goal... I will find 3 or 4 agents all running
this test and doing nothing while waiting."*

The fast tier (`run-scoped-suite.sh`), measured on a live box with the fleet
running: 5 of 1,442 test files in 0.3s, 22 of 1,443 in 8.2s. It is safe beside a
live daemon and from a worker Body because it pins `STORAGE_BACKEND=local`
itself and logs outside the synced tree.

## Why a triaged FAIL can qualify for the fast tier (g-115-13120, 2026-10-23)

Criterion (a) used to read "verdict is PASS". A PASS is a property of the
SELECTION, not of the change (rb-11248), so one standing red in a commonly
selected file denied the fast tier to every later change that selected it.
Measured 2026-09-18 (rb-11248): a two-file change selected 147 tests and failed
on one test that failed identically solo, never referenced the change, and was
already owned. Measured 2026-10-22: a scoped run for g-115-13062 + g-115-12044
failed on 23 standing reds, none new, and clearing them by hand took about an
hour. `run-scoped-suite.sh --triage` (`core/scripts/_scoped_triage.py`) runs
that manual triage.

**Why three conditions, all required.** Each answers its own question, and
none implies another. *Pre-existing* says the change did not cause the red.
*Owned* says someone is already fixing it: "pre-existing" is not "tracked"
(method item 13), and a goal that names only the file is not an owner
(guard-1801). *Outside the change* is the one the other two cannot replace. A
red test stops at its first failure, so it never runs the code after that
point, and a change that broke that code is invisible to it: its red masks the
change. That is why a red that reaches the change keeps the full tier owed,
and why that full run must come from a box where the test passes. On a box
where it is red, the full run is masked the same way. A label the triage
cannot establish counts as not met (it fails closed), so the block reads
`FAST TIER: QUALIFIES` only when all three hold for every red. That says
nothing about a label it did establish: that one can still be wrong where the
reach check is blind (see "What risk remains"). The sentence "Every label fails
closed" stood here until g-115-13237 retracted it for that reason.

**Why the reach check reads the test instead of tracing it.** Tracing which
code a red test runs (coverage) sees only the part before its first failure,
which is the part that cannot be masked. So the check reads the test: the test
(its whole class, for a method), every module-level name it uses, every
fixture it requests from its module or conftest chain, every autouse fixture
and `pytestmark`, and the repo modules those import, transitively. It matches
the spellings run-scoped-suite selects by (`_variants`). Docstrings and
comments do not count: prose mentions are how unrelated files get selected in
the first place (rb-12410, rb-100154). A fixture, test def or file it cannot
read is "cannot tell", which counts as reaching the change. Calibrated
read-only on 11 of the 2026-10-22 reds (change set of 5542d32125 + fd0d403756,
14 files): 6 reach the change (2 name `iteration-push.sh` at module level, 1
names a changed test module, 3 sit in test files the change itself edited) and
5 are outside. Reading those 5 by hand agreed: local helpers only.

**Why both arms run in one copy.** The A/B re-runs the reds alone in one
detached worktree: without the change first, then with the change copied in.
A live-tree run against a worktree run varies two things, the change and the
tree, and the tree usually wins (rb-9464, rb-8802). Stashing the change in the
live tree would keep one tree, but it moves files that peers and a live daemon
are reading (rb-11605). The copy must also reproduce the failure the scoped
run saw, so each red has three readings and one signature (the last traceback
location plus the message's first line). A red the copy fails differently,
including one that depends on test order, is not labelled pre-existing.

The copy is pointed at the live world and meta, because a worktree holds
tracked files only (guard-5253). The agent's `local-paths.conf` is copied, and
on a `.mind-data` box the two resolved paths go into the copy's
`.mind-data/.env.local`, which `_paths` reads first. Only those two keys are
written: the live `.env.local` is never copied. The copy is checked to hold
the change (guard-5365), and it imports its own modules, never the live
tree's: `PYTHONPATH` is dropped (rb-11605).

**Why the copy cannot see the daemon.** guard-5702 says a worktree suite needs
`daemon.port` copied in. guard-6394 says a worktree run beside a live daemon
has killed it, cause unknown. The triage runs on every agent's box, so it
takes guard-6394's side: no `daemon.port`, and `RT_NO_AUTOSPAWN=1`. A red
that needs the daemon then fails in the copy otherwise than in the scoped run,
and is not labelled pre-existing. That costs a full run, never a false pass.

**What risk remains.** The labels were wrong while they looked established in
six ways, found 2026-10-24 by a fresh-eyes review at 1fb47c9aab and closed by
g-115-13237, each probe now a committed regression test: a test that loops over
a directory names no file in it (bd649573dd); an arm killed before pytest wrote
its report left the previous run's fixed-name report to be read as this run's
(b07f039393); the base copy still saw the change when a path was outside git
(bd649573dd), when a rename left its old path out of the change set, and when
the arms inherited the live `PROJECT_ROOT` (both b07f039393); and a qualifying
FAIL never ran the selection's `main()`-style files, which a PASS runs
(f03d8f8963). 1dacceb6a0 made a change set that git will not give leave every
label unmet instead of raising.

What is still not seen is a limit of reading the test statically, stated here
rather than closed:

- a subprocess call to another script that calls the changed one, and a path
  built at runtime from pieces that never spell the file. The manual triage it
  replaces had the same blind spot, because it grepped the test file;
- a sweep inside a helper the test CALLS, and a sweep done by a program the test
  RUNS. Following sweeps through the import closure marked 99.3% of 2,299
  sampled tests as reaching a change that touched nothing they use, so no FAIL
  could ever qualify (`test_a_sweep_in_an_imported_module_is_not_followed`);
- two causes that fail the same bare assertion (`assert rc == 0`), which share
  a signature.

A changed `conftest.py` (or any module a reached fixture, autouse fixture or
pytestmark is defined in) is no longer a blind spot (g-115-13815). A fixture does
not name the conftest it lives in, so the name check missed it: measured
2026-10-31 at ebbe807706 in a throwaway repo, a change that broke an assertion
the red never reaches printed `FAST TIER: QUALIFIES`, while the same break in an
imported helper read `DOES NOT QUALIFY` (probe: `world/audit-reports/g-115-13237/`).
`reference_evidence` now reads a red as reaching the change when a reached node's
defining module is itself in the change set; a changed conftest outside the red's
chain still qualifies. Pinned by `test_scoped_triage_changed_conftest.py`.
Criterion (d) still owes the full tier for a changed `conftest.py`.

**Why the three labels are not three independent chances.** A false qualify
needs the reach check to miss, a copy that fails the red with the same
signature with and without the change, and an open goal that names that test.
This section used to say a false qualify "needs all of these at once", which
reads as a joint rarity. The last two come together when the red is a STANDING
red: a test already failing at the base for another reason, whose first failure
hides the new break, is pre-existing and owned because it is standing. The reach
check is then the only barrier, so one blind spot in the list above is enough.

## Why the scope names THREE testpaths (g-115-3748, 2026-07-31)

Every `pytest core/scripts/tests` invocation in the rule names **one of the three
testpaths `pytest.ini` declares**. The other two are `mind_api/tests` and
`core/tests/gates`. Until 2026-07-31 `run-full-suite.sh` collected only the
first, so an agent could follow the rule perfectly, read `VERDICT: CLEAN`, and
have executed **zero** gate tests and zero daemon-endpoint tests.

Measured that day: 109 files / **1,448 tests** never ran, and **12 of them were
RED** — 5 in `core/tests/gates` (one for 36 days) and 7 in `mind_api/tests`.
Being red is the smaller half. These are the GATE and daemon-endpoint suites:
the layer the framework trusts to refuse bad writes and to keep CLI/daemon output
in parity. An unverified enforcement layer fails silently and upward.

The runner now resolves its roots from `pytest.ini` `testpaths` rather than a
hardcoded dir, so a future test tree joins the suite by being declared in the
config — no edit to the rule, and no second source of truth to drift (that drift
IS this defect: the runner shipped 2026-07-26, five weeks after the config
already declared three paths).

**`mind_api/tests` has been IN the chunked pool since 2026-08-20 (g-115-6942).**
History, kept because its lessons generalize: the tree spent 2026-07-31→08-20 in
`DEFERRED_TESTPATHS` (announced-and-skipped; opt-in `RUN_DEFERRED=1`) after
failing en masse at end-of-invocation — 411 reds at rung 16, 271 at rung 20 —
while passing alone; neither ladder escalation nor an own process fixed it. The
cause landed as **g-115-5651**: `get_backend()` memoizes `_ACTIVE_BACKEND`
process-wide while conftest restored only the env VAR, so one own-cloud test
poisoned every later test in its process. The reset fixture now lives in BOTH
test-tree conftests (the mind_api mirror closed the mixed-chunk vector), and the
fold-back was accepted on measurement (6.8.0-137-generic, 2026-08-20):
standalone 1,386/1,386 green; own-process at end-of-invocation green; folded
acceptance run 16,099 passed / 5 failed with every red pre-owned and none in
`mind_api/tests`. Four genuine reds the measurement surfaced were fixed, not
skipped (set_at daemon/CLI parity port, claim-sid harness pin, citation lane pin,
conftest MIND_SID coverage).

**Correction made at extraction.** The rule's Mind-framework table still said
`run-full-suite.sh` covered "NOT `mind_api/tests`", which contradicted the
paragraph above. Re-measured 2026-09-24 (alpha): `DEFERRED_TESTPATHS =
set()` at `core/scripts/run-full-suite.py:104`, and `pytest.ini` declares
`mind_api/tests`, `core/tests/gates` and `core/scripts/tests`. The row now says
the runner covers all three.

## Why `proc-match.sh` and not `pgrep`

The concurrent-run trap was found on this rule's own history: **two
`run-full-suite.sh` invocations running CONCURRENTLY** (measured 2026-07-31, ~11
min overlapped — the chunked-half `TOTAL:` line makes a run look finished while
post-chunk phases are still writing).

`pgrep -af "[r]un-full-suite"` stood in the rule until 2026-08-31 and ran on ONE
of three platforms: Windows/MSYS has no pgrep (measured — `pkill` IS present, so
the gap is invisible at a glance), BSD/macOS lacks `-a`. The obvious Windows
fallback is worse: MSYS `ps -ef` prints no arguments, so `ps | grep` returned
**0 while 4 matching processes were live**. `proc-match.sh` branches
PowerShell/`Win32_Process` vs POSIX `ps -eo pid=,args=` and prints the
`pgrep -af` shape everywhere.

It also closes three silent lies the bracket could not (guard-3159, guard-1238).
Without `-f` a live run's process NAME is `bash`, so `pgrep -c` returns **0
against a run that is executing** — a false NEGATIVE, the premise under which
someone reads a verdict-less log as dead or launches a second run (2026-08-11,
bravo, 6.8.0-137-generic: `pgrep -c` said 0 while `pgrep -af` showed 2 live
PIDs, log mtime 2s old). The bracket stops the matcher matching its OWN argv but
never an ENCLOSING wrapper's, so folding the check into the launch aborts the
launch it protects — a false POSITIVE (2026-08-01, alpha,
6.8.0-136-generic: a clean process table reported one phantom whose only cited
PID was the guard's own wrapper). And the matcher can match itself: the script
snapshots before matching and drops its own PID.

## Why `VERDICT: GENUINE` can be false (g-115-4336)

Every method item tells the reader to trust the VERDICT above the numbers. That
advice holds for `INVALID`, which is fail-safe. It does NOT hold for `GENUINE`.
Measured (g-115-3748, Linux 6.8.0-136-generic, own-cloud, live fleet,
16 chunks): `TOTAL: 8828 passed, 261 failed, 10 errors` /
`VERDICT: GENUINE failures -- trustworthy, act on them`, with **411 of 434 failures sitting in the
last TWO of sixteen chunks** and chunk 15's exact 47-file list re-running **solo
to 5** — the known byte-compat reds. ~233 failures were positional, and the
classifier emitted **no reason at all**.

The mechanism, measured by calling the classifier on its own logs:
`_positional_profile` buckets by the `[NN%]` in pytest progress lines, but each
chunk is its own run emitting its own 0→100%, so on an N-chunk concatenation the
percentage resets N times and the "first third" is sampled from ALL N chunks. A
cluster confined to the tail chunks is smeared uniformly across every bucket —
here `early 2.85%` vs `late 5.57%`, a 1.96x ratio under the 5x threshold.
Chunking (the exhaustion *remedy*) is what blinds the exhaustion *detector*, and
the blinding scales with the chunk count. Tracked by **g-115-4336**.

A SMALL MID-RUN POCKET is missed for the opposite reason: it is not positional at
all, so there is no skew to detect however the buckets are computed. Measured
2026-08-12 (alpha, `uname -r` 6.8.0-137-generic, own-cloud, 16
chunks): `TOTAL: 11673 passed, 14 failed` / `VERDICT: GENUINE`, with all 14 in
chunk 09 and chunks 10–15 clean after it — every failure a uniform `rc=4`
(daemon-unreachable) across two whole files, and **23/23 green solo**. Fourteen
failures look individually plausible enough to triage one by one, which is
exactly how a reader spends an hour on a daemon blip.

Four boxes hit one stable signature — chunk 09, three pipeline/pending files at
15/8/6, all green solo. The tempting chunk-local-collision reading of it was
**FALSIFIED** 2026-08-17: chunk 09's exact 59-file list re-ran in the same order,
same process, same pin, with 0 failures. Chunk 09 is where those files sort to,
not the cause. The cause was the memoized-`_ACTIVE_BACKEND` poisoning (above),
closed by **g-115-5651** 2026-08-19. Four dated per-box reproduction blocks of
that signature — 2026-08-15, 2026-08-16, 2026-08-17, and
the g-115-5651 root-cause note — were FOLDED into
`world/readings/run-full-suite-baselines.md` § "Chunk-09 GENUINE-but-false
signature" on 2026-09-10 (g-115-9602). Open the ledger only if a FRESH
occurrence needs the prior counts to compare against.

## Why the Live-Daemon Exception pins `STORAGE_BACKEND=local` for every runner (2026-05-31 → 2026-07-26)

The daemon-lifecycle integration tests caused two daemon storms on 2026-05-31
(the second was an agent running this suite to verify its own deep-code change).
The resolution while a live daemon is present is the B16 durable fix, landed
2026-06-01.

**The marker does not bound the spawners.** Observed 2026-07-26: an unmarked,
ostensibly-hermetic test (`test_post_state_update_metric_gate_category.py`)
recycled the live daemon out from under the running fleet — its tmp
`local-paths.conf` did not isolate it, because `.mind-data/` outranks the conf in
the resolution chain. With the g-115-3329 refusal the failure is loud instead of
a silent fleet-wide repoint. Excluding the marked tests, the suite is hermetic in
its FILESYSTEM resolution: the in-process `_daemon_fixture.py` / `running_daemon`
fixtures bind a thread-local daemon in a tmp project root and set `RT_DIR` for
their subprocesses.

**The refusal read the env var, and a test can drop the env var (g-378-19447,
measured 2026-12-20).** A scoped CI run left a detached `mind_api.src` daemon
alive in its clone (parent pid 1, the clone as cwd, a `daemon.port` in the clone's
`mind_api/state`). Two tests of `test_tree_update_stdin_and_argv_guards.py` launch
the real `tree-update.sh` wrapper with a hand-built `env=` dict (`STORAGE_BACKEND`,
`PATH`, `HOME`), so `PYTEST_CURRENT_TEST` and `RT_NO_AUTOSPAWN` were both absent
below pytest; the wrapper reached `rt_ensure_running` and `rt_spawn` in the default
shared `RT_DIR`, and every gate keyed on those variables read "no test parent". A
replay of the cut run's 648-file selection under the CI environment with a spawn
tripwire recorded exactly two daemon spawns, one from each of those tests. The fix
reads the process ANCESTRY, which a child cannot scrub: `core/scripts/_under_pytest.sh`
walks the `/proc` parents for a `pytest` argv item (it fails open when `/proc` is
unreadable), and `rt_ensure_running`, `rt_spawn` and `mind-api-start.sh` ask it. A
test that runs the launcher on purpose against a throwaway tmp project tree says so
with `MIND_ALLOW_SHARED_DAEMON_FROM_TEST=1`, as the clone cases of
`test_daemon_start_env_scrub.py` do. Pinned by `test_under_pytest_spawn_gate.py`
(fake `/proc` trees, plus a real pytest ancestry under a scrubbed env), with 14 of
14 sabotages of the gate going red.

**The storage-key collision (2026-07-09).** On an own-cloud box
(`STORAGE_BACKEND=own-cloud`, this repo's default when a live daemon serves
agents) the "hermetic" claim is FALSE. Tests that seed a tempfile world and write
via a subprocess (e.g. `test_defer_to_unblock_integration.py`) inherit own-cloud,
because their subprocess spawn does `env = os.environ.copy()`.
`OwnCloudBackend._s3_key` derives the S3 key from `customer_prefix+env_id+`
filename, NOT from the `MIND_WORLD` tmp-dir override, so the tmp write collides
on the PRODUCTION S3 key and truncates the real store. On 2026-07-09
`world/aspirations.jsonl` was truncated from 22 aspirations/1366 goals to a lone
`asp-555` fixture (recovered from a `.history` snapshot via a fenced re-PUT).

**Why "prepend to pytest" was too narrow.** The 2026-07-09 truncation did NOT
come from `pytest core/scripts/tests`. `test_defer_to_unblock_integration.py` is a
`main()`-style file with zero `test_` functions, so pytest collects 0 from it and
never runs it. The real runner was the bash aggregator
`core/scripts/tests/run-asp-257-suite.sh` (suite 6/6 =
`python3 …/test_defer_to_unblock_integration.py`), invoked to validate a
capability-gate change. About 18 pytest-collected world-writers in
`core/scripts/tests` do `os.environ.copy()` and are S3-collision-capable under
own-cloud; the conftest pin covers those. See guard-955, rb-2983, and
`exp-owncloud-s3-collision-truncation-2026-07-09`.

`RUNTIME_DIR` lets a spawn-and-check-own-files test avoid hijacking the live
daemon's `mind_api/state`. It does not make the orphan test safe, because that
test counts processes by command line, not by runtime dir.

## Why the pin stops at the runner's own process (g-353-127 firing 37, 2026-10-28)

The pin is a property of the process that RUNS tests, and an environment variable
travels to every child that process starts, including children it did not mean to
start. On 2026-10-28 a loop close was launched as `env STORAGE_BACKEND=local
recurring-close.sh ...` (bravo, a fleet box, `uname -r` 6.8.0-142-generic). The close's
verify phase runs the world's full domain suite, but `domain-suite-gate.py` pins
`STORAGE_BACKEND=local` on its own pytest child, so the close needed no pin. Its
iteration-push merged 23 origin commits (`125b8ccca410..5327ab0ef695`) that changed
`mind_api/src/endpoints/aspirations_write.py` (`mind-api-code-changed.sh` rc 0).
`core/githooks/post-merge` answers a daemon-code merge with a detached
`mind-api-start.sh --restart` in the merge's own environment, and the launcher
scrubs the caller's environment only when `PYTEST_CURRENT_TEST` is set (line 871;
its header treats any other launch as a deliberate operator). `spawn.log` at
14:05:29 shows the result: `inherited='local' .env.local='own-cloud'`, then
`resolved STORAGE_BACKEND=local`, pid 1807726. The shared daemon served a
LocalBackend for 12 min 14 s (14:05:28 to 14:17:43). The calling process was not
traced; the hook text, the code-changed result and the same-second merge establish
it. `post-commit` carries a byte-identical restart spawn, and `rt_try_autospawn`
(`_runtime.sh`) shells the same unscrubbed launcher on rc=3, so a pinned parent
reaches the shared daemon by three automated routes. `rt_spawn` is the one
chokepoint that scrubs unconditionally.

Recovery followed guard-5783 and lost nothing, which was timing, not design: the
close state had landed at 14:03:23 to 14:03:53, before the respawn, and no other
agent runs on that box. Containment was PROVEN, not assumed: the four goals the
window touched were byte-identical in the archive and the live store; all 36
changed goals were newer in the live store; the 99 goals present only in the
pre-restart copy were all in the live aspiration's `archived_census.evicted_ids`
(a `{status: [ids]}` dict, so compare against the flattened lists, not its keys);
five append-only logs held every archived row. Fix g-115-13498; the detection that
would have flagged it within one cadence pass is g-115-8616, pending since
2026-09-02.

RESOLVED (g-115-13498, alpha worker Body, `uname -r` 6.8.0-142-generic, 2026-11-02).
One chokepoint replaced the per-caller list: `mind-api-start.sh` now scrubs the
`_daemon_env_scrub.sh` keys on EVERY spawn of the shared daemon (the project's own
`mind_api/state`), not only under `PYTEST_CURRENT_TEST`, so the git hooks,
`rt_try_autospawn`, the endpoint flip, the SessionStart hook and `framework_pull.py`
(which runs the launcher from Python and was not on the 2026-10-28 list) all arrive
scrubbed. `--keep-env` is the one explicit opt-out for an operator who wants a hand-set
identity on the shared daemon. A spawn into an isolated `RUNTIME_DIR` from a non-test
parent stays unscrubbed, and a pytest parent is scrubbed whatever the flag. Pinned by
`test_daemon_start_env_scrub.py`: its shared-runtime cases run a COPY of the launcher in
a tmp project tree (the launcher derives its root from its own path, so the clone's
`mind_api/state` is the "shared" dir and this box's is never named), each with a
mutation proof. `daemon-backend-parity.py launcher` reads those tests, and its `live`
mode confirmed this box's daemon serving the backend a clean launch resolves. The pin
advice above stays: a pin still travels to every child, and `--keep-env` or a direct
`python -m mind_api.src` launch is unscrubbed by design.

## Evidence behind the method items (g-115-1496 block)

The dated per-run baseline rows that used to sit above the method moved to
`world/readings/run-full-suite-baselines.md` on 2026-08-17 (g-115-6469). Nothing was
deleted: 46,595 B of run records were 12.9% of the fixed preamble that loads on
EVERY turn of EVERY agent, and almost no turn needs them. The block asked for new
rows to go to the ledger while offering nowhere else to put one, which is why
eleven more arrived anyway.

- **Item 1 (VERDICT first).** A clean-looking TOTAL with no stopped percentage and
  no failing file anywhere can still be `INVALID (contended)`. Six independent
  confirmations across four boxes.
- **Item 3 (log corruption).** The sync layer REPLACES the log at a new inode while
  the writer still holds an fd on the old one, so the writer trickles into an
  orphaned inode. Measured, not inferred. **Duration is the discriminator, not
  size**: a 13.2 MB fast write survives; a 60-second trickle does not. Treating
  the NUL check as a filter is what lets the silent variant through, and it sends
  a reader up the chunk ladder for hours against a cause no rung can fix.
- **Item 4 (ladder never inheritable).** One box went CLEAN-at-16 → INVALID-at-16
  → CLEAN-at-20 inside two hours. The ladder does not track partner count either:
  16 was INVALID with 4 partners and CLEAN with 5, on different days.
- **Item 5 (TOTAL).** Three same-tree runs will not reconcile on TOTAL. For a
  population figure use `--collect-only`, which counts one thing the same way every
  run.
- **Item 6 (CLEAN scope).** A genuine red in the invisible or domain half rides
  out under a clean verdict otherwise.
- **Item 7 (--triage).** Ownership is scored on the failing TEST's node id over
  four narrative fields (g-115-10242).
- **Item 8 (never pipe).** Committed live once: a notification reported exit 0 for
  a contended run with no verdict anywhere in the captured output.
- **Item 10 (hostname verbatim).** A box nickname has named at least two different
  machines (one Linux 6.8.0-136-generic, one WSL2 6.6.87.2). That is how a same-day
  RED and GREEN for one test on "the same box" turned out to be two boxes.
- **Item 11 (diff the env).** A filed "Windows portability" finding turned out to
  be a forked fixture missing an `MIND_WORLD` pin. It reproduced on the GREEN box
  by setting that one var.
- **Item 12 (re-run solo).** On one re-measurement, all four files the rows named
  as red were GREEN. One file passes 63/63 solo and fails only in-suite.
- **Item 13 (pre-existing ≠ tracked).** Establishing that a failure is not yours
  is the easy half and is where the check usually stops. One pair sat unowned for
  a day behind a cited goal that merely mentioned their file.

## Why the traps (the g-115-1496 runtime measurement)

The daemon-safe full suite took ~32min (measured: 1916s; 2231 passed / 2 failed /
1 skipped over 2234 selected). The runtime concentrates in a handful of
subprocess/integration tests that shell out to real git/bash/filesystem ops under
OneDrive contention — NOT primarily the daemon round-trips one might assume. The
slowest 20 sum ~880s (~46% of total) over <1% of tests: `test_promote`
seed-preflight/PR dry-runs (139s + 135s), `test_utilization_stats` real-repo
audit (77s), `test_orphan_root_sweep_mode_d_integration` filesystem scans (~180s
across 5), `test_post_state_update_gate_committed_files_only` daemon round-trips
(~60s across 3). Collection was silent for >50s because of heavy module-level
imports across 265 files.

Trap 2: `tail -f` (and most pipe buffering) holds output until EOF on Windows, so
you see nothing until the run finishes.

Trap 3: under g-115-1496 the suite was backgrounded and ran to completion (1916s)
across turns; it was NOT killed. But a bounded waiter loop timed out at ~12.5min
("may be hung") because the suite needs ~32min, and the background task's own
stdout looked empty because output went to the redirect file. Both signals falsely
read as "dead". Ground truth was the redirect file, which accumulated steady
progress the whole time.

Trap 4: guard-6148 (measured 2026-09-06) retired the prior "reducer backgrounds
it, harness notifies" instruction, because the Bash `timeout` cap kills a
`run_in_background` suite mid-chunk. The bare interruptible-sleep busy-spin cost
~20 turns over a 32min wait, and that incident is what motivated `EXTERNAL_WAIT=1`.

The faulthandler bound: 600s is 10min, well past the 139.61s slowest legitimate
test. A true hang therefore fails loud with a stack pointing at the stall instead
of buffering forever, on a pytest that declares `faulthandler_exit_on_timeout`. On
7.4.4 only the stack half holds and the hung process keeps running (g-115-6801;
`pytest.ini` has the box check).

## Why the Live-Fleet Exception (g-115-3085, 2026-07-25)

Running the ~5,200-test suite in ONE process while the live fleet runs on the same
Windows box exhausts Windows process/desktop-heap resources partway through.
Measured: one contended run reported **564 failed / 4,672 passed**. The same tree,
re-measured properly, was clean. `test_release.py` alone accounted for 37 of those
failures and passes **88/88 when run by itself**. Measured distribution of the 564:
0 failures across the first 1,368 tests, then 19–27% in the final decile. A genuine
regression fails from the START (changed scripts are used throughout), so an
all-late profile is near-conclusive evidence of exhaustion, not code.

The manual chunk recipe, from before `run-full-suite.sh` did this itself. Fresh
processes reset accumulated handles per chunk; a single process cannot recover
them.

```bash
S=agents/$MIND_AGENT/temp/scratch/$MIND_SID; mkdir -p "$S"
ls core/scripts/tests/test_*.py | sort > "$S/all-tests.txt"
split -n l/4 -d "$S/all-tests.txt" "$S/chunk-"
for c in 00 01 02 03; do
  STORAGE_BACKEND=local python -m pytest $(cat "$S/chunk-$c" | tr '\n' ' ') \
    -q -m "not daemon_integration" > "$S/chunk-$c.log" 2>&1
  tail -1 "$S/chunk-$c.log"
done
```

## Details trimmed from the per-area table

- Capability-gate row: the four `main()`-style suites sat red 3 days undetected,
  masking a real NameError (g-115-2343 / rb-3678).
- Invisible-suite row: measured 2026-07-29, 71 `.py` + 19 shell = 90
  files. Do not trust that count; `run-invisible-suites.sh --list` re-derives it.
  The g-115-2349 baseline sweep found 9 silent reds of 69.
- `mind_api/src` row: ~1,386 tests exercise that code directly. Before
  2026-08-20 the tree was deferred from the runner, and this command was the whole
  coverage.
- SKILL.md row: a bare `skill-evaluate.sh <skill-name>` errors
  `unknown subcommand`. It needs a subcommand (read/report/underperforming/score),
  and `score --skill <s> --goal <g>` rates RUNTIME skill-on-goal performance, not
  a static SKILL.md edit. g-115-7706: a bulk pass relocated front matter, 8
  blockquotes and 10 bold directives in start/SKILL.md, while 94 targeted tests,
  domain-leak-check AND the pre-completion re-read were all green.
- External-domain row: the close gate runs the domain suite SCOPED by default (g-378-17242; a per-box trial under
  g-115-16152 before): the test files that name a changed file plus the tests that sweep the live tree. A whole run
  no longer fits the gate's 1500 s bound (zeta measured 2792 s on 2026-12-06 and 3660 s on 2026-12-08; of the 582 firings in the 30 days to
  2026-12-08 that did not end as a noop, 481 failed open: the 288 since 2026-11-24 all record the timeout as the cause
  and the 193 before it record none), so a green close certifies the named tests
  and the sweeps, not the whole suite, and the gate says which changed files no test names. The baseline is refreshed
  only by a whole run, so on a box whose baseline predates a red sweep (one box: baseline 2026-11-12, the two bare-bash
  lints) a scoped close blocks until the red is fixed or overridden with a named cause; 10 of the 13 overrides since
  2026-11-26 name those lints. `DOMAIN_SUITE_SCOPED=0` asks for the whole suite.

## Why the recommender is advisory

The advisory posture mirrors the pre-apply consult gate (g-115-826). Visibility
beats fail-loud here for two reasons. (a) Running a 60-test Python suite or a
`./gradlew test --no-daemon` is a 30s–5min wall-clock cost that should be a
deliberate LLM choice, not an automatic forced run on every deep closure. (b) Some
deep closures are documentation-only ("modified SKILL.md but the change is pure
narrative"), where the suite adds no signal.

## Cross-references

- `.claude/rules/run-full-suite-after-deep-code.md` — the rule this explains (authoritative)
- `world/readings/run-full-suite-baselines.md` — the dated per-run ledger
- `core/config/rationale/suite-run-voided-by-loop-merge.md` — why a worker's suite must finish inside its unit
- `core/scripts/_scoped_triage.py` — `run-scoped-suite.sh --triage`, the labels behind criterion (a)'s triaged FAIL (g-115-13120)
- `core/config/conventions/hot-path-size-budget.md` — why prose moves out of rules
- g-353-118 — the extraction; g-115-6469 — the path scoping and the ledger move
