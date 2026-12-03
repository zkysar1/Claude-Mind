# Booked Runs

A booked run has a stated goal ("learn this"), a booked length and a launch time.
While it is live the mind plans how to learn what was asked, studies, practises,
checks itself, queues the next step and writes a progress note for each day. Its
own idle brake does not end the run early. The **host** below is whatever
launches the run and runs the machine.

Code: `core/scripts/booked_run.py` (wrapper `booked-run.sh`). Tests:
`core/scripts/tests/test_booked_run.py`.

## The booking: `<project root>/booking/booking.json`

One writer: the launcher. Everything else only reads it, and the agent's own tools may not
write it: path-resolution-hook refuses a Write, Edit or MultiEdit to it and bash-store-write-guard
a Bash write (P7 review, 2026-12-01: a `booking:` cite proves an owner's ask only because
nothing else writes the booking; `core/scripts/_owner_proof_paths.py`).

| Field | Required | Meaning |
|---|---|---|
| `launched_at` | yes | ISO 8601 launch time; a time with no zone is UTC |
| `booked_seconds` | yes | a number above 0, at most 31 days: the length the person booked, not a shorter cap the host puts on one server session |
| `statement` | yes | what to learn, in the person's words |
| `training_id` | no | letters, digits, `.`, `_`, `-` (1-64, starting with a letter or digit); names the plan folder and the aspiration tag. Default: `launched_at` as `YYYYMMDD-HHMMSS` |
| `examples`, `check_tasks` | no | lists of strings, copied into the plan |

No file means no booked run. An unreadable or invalid file also means no booked
run: every brake works as usual, and the tick reports it under `failed`.

What the launcher owes:
- **Remove or replace `booking.json` on every launch that books no such run**
  (moving it aside, for example into `booking/past/`, is enough). A
  leftover booking whose window is still open would resume in that run, holding
  the brake and queueing learning steps.
- **Keep `launched_at` when the same booking is relaunched**, so the plan, the
  step numbers and the daily notes carry on.
- **Start the mind in autonomous mode on the standard loop.** The tick runs in
  that loop's precheck. Assistant and reader modes have no loop, and the
  per-character loop (`character-loop.md`) has no precheck.
- **Set any server session cap from the booked length** (see the table below).

The tick keeps its state in `booking/state.json` beside the booking. A booking
with a different key or `launched_at` starts with fresh state.

## The tick: `booked-run.sh tick [--apply] [--final] [--reason TEXT] [--json]`

It runs as the `booked-run` always-run precheck lane on every iteration (phase
0.5b.1g), and with `--final` from the graceful stop (Phase GS-2 D3.7). It is
idempotent. It acts from 5 minutes before `launched_at` until the booked end
(`--final` also after the end). A booking a graceful stop marked ended resumes at
the next tick of a later run while its window is open; a second `--final` does
nothing. Without `--apply` it writes nothing and lists what it would do.

1. Writes `world/learning-plan/<key>/plan.md` if it is absent: areas (each with a
   practice task, a check and its result), the examples and check tasks given,
   and a Log. An existing plan is never overwritten.
2. Finds the active aspiration tagged `booked-run:<key>`, or creates
   `Learn: <statement>` (HIGH).
3. When the host ships a skill check (`../bin/skill-check.py` from the project
   root), files one skill-check goal first (HIGH, description starting
   `[skill-check]`): run `python3 ../bin/skill-check.py status` and do what it
   says; it is done when `python3 ../bin/skill-check.py fixed` exits 0.
4. Files the plan goal once (HIGH): rewrite the plan into its real areas.
5. When nothing in that aspiration can be worked, files the next learning step
   (MEDIUM, so the person's other requests are still taken up) while at least 15
   minutes of booked time remain, or a sixth of a booking shorter than 90
   minutes. Every goal carries `origin_signal: user_directive`.
6. A goal filed while a skill check (a goal whose description starts with
   `[skill-check]`) is open is `blocked_by` it, so study waits until the check is
   written down. A check that ends blocked, skipped or expired can never release
   that, since `blocked_by` clears only on completion: goals behind it stop
   counting as workable, study goes on without it, and the plan's Log says so.
7. When nothing can be worked and the last 3 learning steps ended blocked,
   skipped or expired, it files no more: it records `stuck` in its state and the
   plan's Log, the next note says so, and the hold is released. `stuck` is re-read
   from the queue on every tick, so reopened work clears it.
8. Progress notes, `world/learning-plan/<key>/progress-day-N.md`, one per 24 hours
   from launch. The day's note is written on its first tick and rewritten when a
   goal finishes or the booking resumes; a day that passed with no tick gets a note
   saying no work was recorded. `--final` adds why the run is ending and marks the
   booking ended (`ended_at`, `end_reason`; the default reason is `graceful stop`).

The JSON report carries `status` (`no-booking`, `invalid-booking`,
`not-started`, `active`, `ending`, `over`, `ended`, `error`), `key`, `filed`,
`notes_written`, `plan_written`, `stuck`, `failed` and `would`. A queue failure
goes to `failed`, and the next tick retries.

## The brake it holds

`productivity-stop-gate.sh` first runs `booked-run.sh active-until`. While the
booking holds (inside its window, not ended, not stuck) the gate exits 0 before
any scoring: no cool-down sleep and no stop.

## Every way a booked run can still end before its booked time

The host names its stop reasons (for example `duration_cap`); its sidecar reports
the one it sent back to the mind as `last_run_stop_reason`. When the host ends a
run through the mind (`stop-signal-writers.md` §4 and §8), the graceful stop writes
the day's last note first; a host that ends the machine directly skips it.

| Case | What ends it | Reason recorded |
|---|---|---|
| The person stops the run | the host, at the person's request | host `user_step_out`; mind `session/typed-stop-arm.log` (typed `/stop` path), `state.json` `end_reason` |
| Credit is about to run out | the host's budget meter | host `budget_exhausted` (one character's own cap: `mind_budget_cap`) |
| A server session cap shorter than the booking | the host's duration cap | host `duration_cap` |
| The loop cannot execute | `loop-exhaustion-fence.sh`: with the execution diary frozen it pauses at 4 turn-ends and stops at 10 | mind `session/loop-exhaustion-fence.log` (`LOOP-STALL`); host `mind_stopped` |
| Another machine takes the runner | `reducer-self-fence.sh`: another holder, a superseded token or a renewal gap over 1950 s; every other signal holds | mind `session/last-stop-reason` (`reducer lease stand-down (<trigger>): ...`); host `mind_stopped` |
| Learning cannot go on | after 3 dead steps the tick releases the hold; the productivity gate (after its cool-downs) or the host's idle cutoff can then end the run | `state.json` `stuck`, the plan's Log and the day's note; then mind `session/last-stop-reason` (`productivity-stop-gate`) or host `idle_timeout` |
| The host or the machine fails | a crash | the host's run record; the mind's `recovery-gate.sh` records `session/last-stop-reason` at the next start |

The host's idle cutoff is for a resident with nothing queued; while learning goes
on, the tick keeps a step queued.
