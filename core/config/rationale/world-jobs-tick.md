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

## Why one cron line is allowed for a leased job, and nothing wider

The loop callers give the tick the cadence of the loops. Measured over 48 h (g-370-12149), the gap between one box's ticks of a leased job had a median of 29 to 66 minutes
on three boxes, and the lease holder keeps the job between its own ticks, so no number of ticking boxes brings a step that falls due to a post within 20 minutes.
Two steady-cadence options sat inside the framework: a resident runner the job spawns for the length of its lease, and a cron line on the tick. The runner hands over at
the end of its lease and leaves a gap until some loop ticks again, which every step falling due in the gap pays; the cron line costs what guard-7851 names, a scheduler entry
configured by hand that outlives the agents it serves.

That cost is bounded here: the line starts the registry's tick and no other command, runs as the agent the registry's filter names (so on a box without that agent it
starts nothing), exists on one box, and leaves the loop callers in place as the fallback, so its loss returns the old cadence and is not an outage. A line for a job that
holds no lease, or on every box, is not bounded that way and is not covered.

## Why a narrowed line is allowed for a job tied to one box, and what bounds it instead

A job whose inputs live on one box's own disk can run only on that box. Everywhere else it stands down, so the loop callers there are no fallback, and a box that runs
no loop has no caller at all. A full tick from a line on that box would also start every other job of that agent there, which widens what the line does past the one job
that needed it; `--tick --job NAME` keeps the line to that job, through the same gates. What the narrowed line gives up is the fallback: its loss is an outage of the job,
not a slower cadence. So the bound moves from "the loops carry on" to "the outage is reported": the job must tell an agent when a step has been due too long (a precondition
or a monitor that wakes one), and the rest of the bound above still holds (one job, a lease, one box, the registry's agent filter, a line the census of scheduled lines
names). A job that can publish its inputs where every box reads them does not need this variant: the loop callers become its fallback and the line above covers it.

## Why the framework carries a registry of its own (g-306-710)

The world's registry is the right home for what a world decides to run, and the wrong one for what the framework offers every
deployment. A world file of this kind is written by the reducer alone (a worker's write of it is refused as reducer-only), and
most boxes run workers only, so a job the framework builds could not be installed by the Body that builds it, and a deployment
that registered nothing would not get it. The weekly repo-hygiene sweep is that job: it reads every clone a box holds, so it
belongs on every box that holds clones, and those are the boxes that run loops. Three other homes were measured for it first. A
precheck lane runs only where a reducer opens an iteration and is dropped under load (rb-11506@ayoai-mind, rb-9376@ayoai-mind).
A recurring goal runs where one Body claims it, one box per occurrence: its five box-named reports in 53 days name four boxes. A
monitor row names one host, so covering a fleet is a row per host to keep current (rb-506@ayoai-mind).

## Why a framework job ships off, and a world adjusts it

The sweep fetches in every clone and makes two forge calls per repo (146 calls and 102 s on the one box measured), and a cadence
like that is tried on one box before it is every box's. A job that is on in the framework file starts on every box the moment the
file lands, before any world could pin it, and a typo in a pin would leave it on everywhere. Shipping it off fails the other way:
a malformed world entry is skipped and the job stays off.

The world turns it on with an entry of the same name and no `script`. An entry that gives a script already replaces a framework
job, but a world entry may only name a script under `world/scripts/`, so it cannot re-declare a framework job with a pin of its
own. An adjusting entry states only what it changes, so the script, the interval and the timeout stay the framework's, in one place.

## Why a job can be pinned to boxes, and why the pin is world data

`agents` cannot pin a job to one box, because one agent's Bodies are on many boxes. A box-local arming marker could, but arming a
box needs someone on it and leaves nothing to review, while a pin in the world's registry is one reviewed line every box reads, and
the trial ends by deleting it. The pin matches the name the code gives the box, the one report files carry, and ignores case and
punctuation because one fleet writes the same box as `box-a` in one record and `boxa` in another. A box that cannot be named stands
the pinned job down, so a failed name read never runs it everywhere. The name itself is world data and never framework text: a box
name in a framework file is a leak by an owner directive (guard-6792@ayoai-mind), and the hostname gate in `commit-msg` warns on a
commit that adds one.

## Cross-references

- `core/config/rationale/commons-lane-tick.md` — the sibling tick whose shape this follows (stamp first, detached run, fail-open).
- `core/config/conventions/domain-overlay-pattern.md` — the overlay the registry is an instance of.
- `core/scripts/tests/test_world_jobs_tick.py` — the tests, each guard mutation-proven.
