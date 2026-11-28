# Rationale: World Jobs Tick

Referenced from `core/scripts/world-jobs-tick.py`, `core/scripts/iteration-close.sh` and `core/scripts/worker-cycle-preamble.sh`.
Why the scheduler for a world's own scripts is shaped as it is. Registry schema and CLI:
`core/config/conventions/world-tick-jobs.md`.

## Why a tick of its own: not an OS scheduler, a housekeeping lane or a goal

Recurring per-machine work belongs in a framework tick, never in an OS scheduler entry (guard-7851@ayoai-mind). A
scheduler entry is configured by hand on each box, outlives the agents it serves, and is invisible to the loop.

The housekeeping tick was the nearest home and cannot hold this. Its outer gate is six hours; its per-run record
is compared tick to tick by the skip-streak detector, which a job that runs every few minutes would distort; and
its callers are the reducer's close and session start, never a worker. Workers are where most of a fleet's boxes are.

A recurring goal was the other candidate. It runs only where a loop CLAIMS it, behind the goal scorer, and the scorer
ranks janitorial work last by design. A job meant to start every few minutes cannot wait behind that.

## Why two callers, and why a job holds its own exclusion

The reducer's close and every worker's preamble are the two places a loop passes regularly. Ticking from both
means a job outlives the loss of any one box or session: whichever loop is still running starts it. The price is
that every box ticks every job. The tick therefore decides only WHEN on this box. What must happen once per fleet
is the job's own lease, which keeps this file free of any one job's semantics.

## Why the stamp comes before the spawn, and an unsaved stamp means no spawn

A cadence gate whose stamp store can fail must refuse the action, never fall back to running it. A throttle whose stamp
path resolved to nothing once ran an archiver on every unbound call: 57 runs and 8.1 GB of re-uploads in 24 hours,
while the bound caller's log looked healthy (rb-11208@ayoai-mind). The same ordering covers a crash between the two
steps: it costs one interval, where the reverse order could spawn twice. A run that never reports leaves its claim,
which stops blocking after its timeout plus a margin, so no state file can wedge a job for good.

## Why the registry is held to a hard standard

A registry is a world file that agents hot-edit. If a typo degraded to "no jobs", a job would stop with nothing
visible, so an unusable file, a top-level typo and a bad entry are each a named problem on the tick's own summary
line, which the worker preamble prints. A script may only be a file inside the world's scripts directory and its argv
is a list, so editing the registry cannot reach an arbitrary file or a shell. Both are cheap checks beside the cost of
a job that silently never ran, or of a registry that could start anything.

## Why the ledger holds counts, and the verdict comes from the run

A job's output can carry a credential, and a ledger every box keeps would hold it for as long as the file lasts. The
ledger records the verdict, the exit code, the duration and byte counts; `--show-output` shows the output to the
person asking. The verdict is written by the run, after the effect, from what the process returned: a tick that wrote
"ok" at spawn would report every crash as a success.

## Why it is not wider

The write side of a scheduler needs a scheduled consumer, a size and rate policy, and one telemetry line (rb-7741@ayoai-mind).
Here those are the two callers, the ledger bound with the interval and timeout limits, and the summary line. Fleet-wide
exclusion, retry and backoff stay out until a job proves it needs them, and each would belong to that job.

## Cross-references

- `core/config/rationale/commons-lane-tick.md` — the sibling tick whose shape this follows (stamp first, detached run, fail-open).
- `core/config/conventions/domain-overlay-pattern.md` — the overlay the registry is an instance of.
- `core/scripts/tests/test_world_jobs_tick.py` — the tests, each guard mutation-proven.
