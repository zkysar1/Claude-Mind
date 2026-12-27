# World Tick Jobs (world/config/tick-jobs.yaml)

**Audience:** a world's operator or agent who wants a script of the world's own to run on a wall-clock cadence
on every box that runs a loop, and anyone changing `core/scripts/world-jobs-tick.py`.

**Principle:** the framework decides WHEN, the world decides WHAT. The tick reads the world's registry, decides
which jobs are due on THIS box, and starts each one detached. It never learns what a job does: anything a job
must hold fleet-wide (a lease, a claim, a once-per-fleet guard) the job holds itself. Why it is a tick of its own:
`core/config/rationale/world-jobs-tick.md`. The jobs the framework itself offers are listed the same way in its own
registry, `core/config/core-tick-jobs.yaml` (below).

## The registry

`world/config/tick-jobs.yaml`, read through `_world_config` (the overlay pattern: `domain-overlay-pattern.md`), and the
framework's own `core/config/core-tick-jobs.yaml` (below). Both take the entries shown here.

```yaml
jobs:
  - name: widget-sync          # kebab-case, unique, 1-63 characters
    script: widget_sync.py     # relative to world/scripts/, forward slashes, ends in .py or .sh
    args: [run, --quiet]       # the argv after the script: a list of strings, never a shell line
    interval_minutes: 15       # minutes between STARTS on this box, 1 to 10080
    timeout_s: 600             # the run is killed after this long, 10 to 3600 (default 600)
    agents: [agent-a]          # optional: run only on a loop bound to a listed agent
    boxes: [box-a]             # optional: run only on a listed box (cold_snapshot.box_name, case and punctuation ignored)
    platforms: [linux]         # optional: run only on a listed platform (sys.platform: linux, win32, darwin)
    enabled: true              # optional, default true
```

| Rule | Behaviour |
|------|-----------|
| Absent or empty file | Inert and quiet: no job, no problem. |
| Content the loader cannot use (a YAML error, a top-level list), or a top-level key other than `jobs` | A named problem. It never reads as "no jobs": a typo must not stop a job silently. |
| A wrong type, a range miss, an unknown key, a duplicate name | That entry is skipped and named; its neighbours still run. The first of two same-named entries wins. |
| The script | Must resolve, symlinks followed, to a regular file INSIDE `world/scripts/` (`core/scripts/` for the framework's registry). A registry is a file agents edit, so it cannot name an arbitrary file. |
| `boxes` | Pins a job to the boxes it names, matched to `cold_snapshot.box_name()` (MACHINE_ID, else the hostname) with case and punctuation ignored, so `box-a`, `BOX_A` and `boxa` are one box. A box that cannot be named stands the job down. `--force` does not lift this gate. |
| `platforms` | Runs a job only on the listed platforms (`sys.platform` values: `linux`, `win32`, `darwin`; case and punctuation ignored). A job that needs a platform's own module (fcntl.flock, a POSIX-only tool) names that platform and every other box stands it down visibly (`other-platform`, stamps nothing) instead of failing at import on every pass (g-370-12117). `--force` does not lift this gate. |
| An entry with no `script` | Adjusts the framework job of that name (below). With no such job behind it, it is an entry whose script is missing. |

A problem is warned about once on stderr, and it appears in the `problems` field of every tick's summary line until it is fixed.

## What one tick does

Per job, cheapest gate first: `disabled` -> `not-applicable-unbound` / `other-agent` (the `agents` filter, case-insensitive)
-> `other-platform` (the `platforms` filter) -> `not-applicable-unknown-box` / `other-box` (the `boxes` filter) -> `already-running` (a claim younger than `timeout_s` + 300 s) -> `not-due` (the interval; `--force` skips only this one) -> due.

A due job is CLAIMED first (`last_start` and `running_since` stamped), then its run is spawned detached. A stamp that did
not save spawns nothing. A run that never reports leaves `running_since`, which stops blocking once the timeout
plus 300 s has passed. The run releases the claim, stamps its verdict AFTER the effect, and appends one ledger line.

Verdicts: `ok` (exit 0), `failed` (any other exit), `timeout` (killed, the whole process group), `spawn-error` (the
program could not start), `not-found` (the job left the registry between the tick and the run). `consecutive_failures`
counts non-ok verdicts in a row and resets on `ok`; from 3 the summary line names the job under `failing`.

## The framework's own registry

`core/config/core-tick-jobs.yaml` lists the jobs the framework itself keeps on a cadence. Its entries are the ones above, with
`script` relative to `core/scripts/` and held to the same rule inside it. It is git-tracked and ships with the framework, so every
box that runs a loop ticks its jobs with no edit to a world's registry. A job that changes what every box does ships off
(`enabled: false`); a world turns it on, and says where, in its own registry. The file is held to the world's standard: a file the
loader cannot use is a named problem, prefixed `core registry:`, on every tick's summary line, and an absent file is quiet. It holds
`repo-hygiene-sweep`, weekly (`interval_minutes: 10080`, the registry's maximum), off, `risk-lines-tick`, every 30 minutes, off
(`risk-lines.md`), and `cold-snapshot-local-lane`, hourly, off: the per-box lane of the cold snapshot (`cold-snapshot-tick.py --lane local`),
whose other caller is the reducer's close, so a worker box runs it only through this job.

### Adjusting a framework job from the world

The world's registry is read first and its entry of a name wins. An entry that gives a `script` replaces the framework's job
outright, and its script lives in `world/scripts/`. An entry that names a framework job and gives NO `script` adjusts it: the keys it
gives replace the framework's, the rest stand, and the script stays the framework's, read under `core/scripts/`.

```yaml
jobs:
  - name: repo-hygiene-sweep   # the framework's job; no script, so this entry adjusts it
    enabled: true
    boxes: [box-a]             # the trial box; delete this line to roll it out to every box
```

A bad adjusting entry (a wrong type, an unknown key) is skipped and named like any other, and the framework's job then stands as
shipped: off, never on everywhere. An entry with no `script` and no framework job of that name behind it is an entry whose script
is missing.

### Trying a cadence on one box first

A job that changes what every box does for good (a weekly fetch in every clone and two forge calls per repo) is tried on one box
before it is every box's. The world's adjusting entry above names that box in `boxes`: every other box stands the job down
(`other-box`), stamps nothing and spawns nothing. Rolling it out is deleting the `boxes` line there; making the job the framework's
default is deleting `enabled: false` from the framework's entry, announced. A box name never goes into a framework file
(guard-6792@ayoai-mind; the hostname gate in `commit-msg` warns on it): the pin is world data. The trial's evidence is the job's own
ledger rows on that box (`core/logs/world-jobs-tick.jsonl`) and the effect the job leaves in the shared store, never the box-local
state file, which says only what this box did (guard-3967@ayoai-mind) and records that the run exited, not that it reported
(rb-9456@ayoai-mind).

## Files (box-local, gitignored under `core/logs/`)

- `world-jobs-tick/<job>.json` — `last_start`, `running_since`, `last_end`, `last_verdict`, `last_rc`, `last_duration_s`, `consecutive_failures`, `runs`, `last_source`.
- `world-jobs-tick/_registry.json` — the problems already named, so each is warned about once.
- `world-jobs-tick.jsonl` — one line per run, counts only; trimmed to the newest 500 lines past 256 KB.

A job's output is never logged, because it can carry a credential. `--run --job NAME --show-output` prints it to the
caller; a job that needs a log writes its own.

## CLI

| Call | Effect |
|------|--------|
| `world-jobs-tick.py --tick [--source TAG]` | Decide, claim, spawn each due run detached; print ONE JSON line only when it spawned, found a job failing, or found a problem. |
| `--tick --dry-run` | Print the decisions and problems. Writes nothing: no stamp, no state, no warning consumed. |
| `--tick --force` | Skip the interval gate only. |
| `--tick --job NAME` | A narrowed tick: decide and start NAME only, through every gate. A name with no usable entry is one stderr line and starts nothing. For a cron line that serves one job (Callers). |
| `--run --job NAME [--show-output]` | Run one job now, synchronously, and record its verdict. |
| `--status [--json]` | This box's state per job, and the registry's problems. |

Every call exits 0 whatever goes wrong at run time: the tick is fail-open, so no job can stall a loop. (A malformed
command line is argparse's exit 2; both callers use fixed arguments.)

## Callers

`iteration-close.sh` (the reducer's close) and `worker-cycle-preamble.sh` (Phase -0.1, every worker pass). Every box that runs a loop
therefore ticks every job. A job meant for one agent says so with `agents:`; a job that must run once per FLEET
holds its own lease, because the tick has no fleet-wide exclusion. Under pytest the tick is inert unless `WJT_ALLOW` is
set, so a test cannot start a registered job of the real world.

A third caller is allowed where a job's steps must not wait for a loop pass: one root cron line on one box, `MIND_AGENT=<agent> python3 core/scripts/world-jobs-tick.py
--tick --source cron`, every few minutes. It is the same tick, so the registry stays the one place that names the job, and its interval gate is the box-local state the
loop callers share. A cron line is hand-installed and outlives the agents it serves (guard-7851@ayoai-mind), so it is the exception: only for a job that holds its own fleet lease, on
a box the world's census of scheduled lines names, with the loop callers left as the fallback (`core/config/rationale/world-jobs-tick.md`). Choose `interval_minutes` and the
cron period together: the job starts at the first fire at least `interval_minutes` after its last start, and the stamp lands just after a fire, so an interval that is a
whole multiple of the period waits one period more.

One more line is allowed for a job the loop callers cannot run at all: a job that keeps its inputs on one box's own disk and stands down on every other box, when that box
runs no loop. The line goes on that box and calls `--tick --job NAME --source cron`, so it starts that job and no other, and it meets the conditions above (a job that holds
its own fleet lease, on a box the census of scheduled lines names). Its loss stops the job instead of returning the loop cadence, so the job must also report an overdue
step to an agent: a missing clock then surfaces as a finding, never as silence (`core/config/rationale/world-jobs-tick.md`).

## Writing a job

- Exit 0 means ok; anything else means failed. The tick reads nothing else from it.
- It must be safe to run on several boxes at once, and to be killed at its timeout: the whole process group goes,
  and a descendant that holds its output pipe open counts against that timeout.
- Ship it report-only first: register it with an argv that reports, read its own log, then change the argv.

## Limits

No fleet-wide exclusion, no retry or backoff (a failed run waits its interval), no calendar schedule, no output
capture. The cadence's resolution is the loop pass: a job starts no more often than a loop on this box reaches the
preamble or the close, and a box with no running loop runs nothing (unless a cron line calls `--tick`: Callers).
