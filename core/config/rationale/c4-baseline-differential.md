# C4 baseline differential: why it exists and what was measured

Normative text: `core/config/conventions/pull-promotion.md`, "C4 baseline
differential". This file keeps the reasoning that would bloat it.

## The failure it answers

A downstream production deployment did not run `--adopt`, because strict C4 needs
`VERDICT: CLEAN` and that deployment's last full run, taken BEFORE any adoption, had
144 failing tests across about 40 files. Five files carried 65 of the 144 (26, 13,
10, 8, 8), which the deployment described as assuming a multi-agent roster on a
one-agent deployment. It named two fixes and said it would adopt the first tag
carrying either: gate C4 on NEW reds against a same-box pre-adopt baseline, or mark
the roster-shaped tests `fleet_layout`.

## Why the baseline and not the marker

The marker route needs the failing TEST names, and `pytest.ini` records why a fleet
box cannot supply them: the set "is only observable from a `run-full-suite.sh
--triage` run ON a single-agent deployment", and marking whole files from a box where
their tests pass would delete real coverage. How far a fleet box gets anyway was
measured. The five files named above hold 123 tests. A `git archive` of HEAD was run
twice with provider credentials stripped and the same external world and meta paths:
once with the agent roster HEAD tracks (five agent dirs carrying a `self.md`), once
reduced to a single agent dir. The roster-shaped copy passed 123 of 123; the
single-agent copy failed 1 of 123
(`test_duplicate_from_another_agent_is_refused_and_recorded_then_override_sends`).
The deployment sees 65 reds in those same files, so reducing the roster reproduces 1
of the 65. What else the deployment's one-agent state changes is not known (inferred,
not verified: the world state those tests read), and the marked set cannot be derived
from here. A baseline differential is blind to the cause, which is the point: it
handles every deployment-specific red, present or future, with no per-test curation.

## Three traps the design avoids, each pinned by a test

1. **The captured stdout carries no node ids.** On a GENUINE verdict the runner prints
   failing FILES with counts, not test node ids. A parser over that log reads an empty
   set, and a design that treats "empty" as "nothing new" would pass everything.
   Node ids live in `<out-dir>/chunk-NN.log`, so those are what is read, and an empty
   set beside a GENUINE verdict is a refusal, not a pass.
2. **The runner's own `failing_tests()` drops the class and `[param]`.** A differential
   on names would let a new failing parameter of an already-red test hide behind it.
   The parser keeps the full id.
3. **Stale chunk logs.** The runner rotates the previous run's logs into `prev/` before
   starting and the reader's glob is not recursive, so the adopt-commit run's ids
   cannot leak into the baseline's set. A recursive glob is one of the mutants the
   tests kill.

## Why opt-in

Strict C4 is a fail-closed gate and its `suite_is_green` carries the rule "missing
evidence never turns a red run green". Loosening it by default would change the
verification every downstream adopter gets. The flag makes the weaker mode an explicit
operator decision, and the adoption records which mode it ran in.

## Cost

Zero when strict is green. When strict is red and the flag is set, one more full
suite run, on the pre-adopt commit: the adopt-commit run's cost again.

## Not covered

A test that fails on both runs for a NEW reason is invisible to a node-id comparison
(same id, different cause). The report carries the counts so a reader sees how many
reds were inherited.

## Extension to the invisible half (g-358-237)

The first real `--adopt --c4-baseline` on a downstream deployment rolled back. One
of its three causes is this file's subject: the deployment's invisible half was red
BEFORE the adoption (5 of 111 files), and the original design refused before the
baseline run whenever any framework half was red, so no baseline could excuse a
standing red. The causes of those five reds were not diagnosed when this was
decided.

Decided: the differential extends to the invisible half, by FILE; the alternative,
quarantine entries for the standing reds, was rejected. A quarantine entry needs a
triage verdict and an open goal per file, and for undiagnosed reds that is curation
the deployment cannot do before it can adopt. The differential is blind to the cause,
which is the same argument as above, and it handles every deployment-specific red,
present or future.

Where the names come from: not `halves.jsonl`, which keeps the half's rc and one
summary line (`81/84 files passed`), and not a log, because run-full-suite.sh deletes
the half's own log right after recording that line. The runner's stdout carries one
`FAIL(rc=N) <file>` line per red file, and `run_suite()` already captures it for both
runs, so no runner change was needed and the baseline's older runner prints the same
lines. The parser is pinned to the real runner's output by a test that drives
`run-invisible-suites.sh --files` over four tiny files, with the passing-only run as
the positive control.

Traps the design avoids, each pinned by a test: a red invisible half with no name read
is a refusal, never a pass (the half's rc alone cannot say what is new); a baseline
whose invisible half is red but names nothing is a refusal, because "green at
baseline" and "unread" both leave the set empty; and an unreadable baseline
`halves.jsonl` is a refusal for the same reason.

Not covered: the `deferred` half names no files, so a red `deferred` half still blocks;
and a file red on both runs for a NEW reason is invisible to a name comparison, as a
test red for a new reason is invisible to the node-id comparison above.

## Solo re-run of the new reds, and comparable legs (g-374-666)

The first real `--adopt --c4-baseline` of v2.12.99 on a downstream production
deployment rolled back on 47 new reds (103 red after, 162 before). What the operator
measured, all observed by it on 2026-10-12 and none re-run by the goal that built this:

- the 47, re-run ALONE on a rebuild of the adopt tree: 10 passed alone (6
  signal-liveness canary, 2 goal-field append, 2 runtime-store guard) and 37 stayed red:
  22 need a daemon (19 record "daemon unreachable", 17 of those with the start script's
  refusal of a spawn from inside pytest), 12 assume the dev fleet's agents or routing, 2
  fail against the release's own files, 1 needs a strategy file in the test's tmp meta;
- the recorded daemon flags were the same on both legs (all four true), differing only in
  the port;
- the main daemon's access log held no request from the post-state-update gate trio's
  agent slot in the adopt-tree window and 69 in the baseline window.

What that settled, and what was rejected:

1. **Scope (b) as first written would not have fired.** "INVALID when the legs differ in
   `was_up`, `quiesced` or `listening_after_run`" reads flags that were equal on both legs
   of the refused adopt. It also could not be kept literally: `was_up` is the pre-stop probe, so
   on a box where nothing respawns the daemon it is true on the first leg and false on the
   second, and the comparison would call the quietest box INVALID every time. It compares
   `quiesced` and `listening_after_run`, which describe the state the tests ran under, and it
   stays because it does catch a daemon that is up at the end of one leg only.
2. **A during-run sampler was rejected.** The access log shows requests from OTHER callers
   in the adopt-tree window too: a daemon answered for part of both legs. "A daemon was up"
   would not have told them apart. What differed is whether the fixture's own calls reached
   it, and the executor has no per-test view of that. This is also why the asymmetry premise
   stays NOT VERIFIED.
3. **The runner's own `_solo` and `--triage` were not reused.** `_solo` runs `pytest <file>`
   with no `-m`, so it would execute `daemon_integration` tests through the worktree's
   symlinked `daemon.port`, which is the live checkout's; `--triage` prints a free-text
   report and its ownership step asks the daemon. The goal bounded the change to
   `framework_pull.py` and its tests, so the runner could not grow a mode. The solo command is
   therefore written in the executor from the runner's own (interpreter, worktree cwd, env,
   the one marker term every leg carries), and the tests run the real pytest against it.
4. **Clearing a red that also fails alone on both trees was refused** by the goal. It is where
   most of the 37 would go, and it is a different decision: it accepts a standing red that the
   chunked baseline merely masked.
5. **Population (guard-2920) is node accounting.** The leg's per-file counts cannot be read
   back (`addopts = -q` prints no per-file rows), so the check is that every red is
   re-executed alone, shown by a `PASSED` or `FAILED` line.
6. **Randomness (guard-3432) is a scan of the test file.** 32 of 1761 test files (1.8%) match
   the use-shaped pattern, against 161 (9.1%) for the bare words; the wider pattern would put
   a tenth of the tree out of the remedy's reach. A source that lives only in the code under
   test is not seen.

Cost: zero when nothing is new. Otherwise one more worktree, and the files' own runtime,
bounded at 1800 s per file and 3600 s for the whole adoption.

Accepted trade-off. A red that passes alone while failing in the chunked run is test-order
or shared-state pollution (guard-2139), which the goal calls contention. A release can in
principle cause such pollution (a changed shared fixture that a later test in the chunk trips
over) and this mode clears it: the baseline differential is blind to cause, and so is this.
The verdict it gives is "the adoption added no red that its own file can reproduce", and it
says so by listing every cleared id.
