# Rationale: The core clock

Referenced from `core/scripts/clock.py`. Why the clock is an OS timer with one lease per scheduled slot, and
what it does not do.

## Why an OS timer and not a loop tick

The loop ticks (world-jobs-tick, the iteration-close cadences) run when an agent runs. Work that must happen at
a set time, whoever is working, cannot depend on a session or on the daemon, so the carrier is the OS timer,
installed per box by `clock-install.sh`. Box-local chores stay in the framework ticks (guard-7851): the clock is
only for fleet-timed work, where one box out of several must act once.

## Why cron or systemd

Some boxes have no cron, so the installer writes a cron line where `crontab` exists and a systemd service and
timer (which need root) where it does not. A checkout holds only one of the two, so no box ticks twice a minute.
The systemd service sets `KillMode=process`: the tick starts each run detached and exits, and the default would
kill the run along with it. Both timers set `TZ=UTC`, so job scripts write UTC times on any box.

## Why a lease per slot, keyed on the scheduled time

A job names several candidate boxes so that one box being off does not stop it. Every candidate names the slot by
its SCHEDULED time, not by the time it woke, so all of them contend for the same name, and the store's
conditional write gives exactly one winner (`s3_lease_store.py`). A standby waits its delay, then finds the slot
taken or free.

## Why a done mark and not a release

A released lease is a tombstone that reads as free, so a late candidate would run the slot again. A finished run
instead renews its lease far past any catch-up window. A holder that dies never renews: its short run lease
expires and a standby takes it over.

## Why only the latest slot

A box that was off does not replay a backlog. Only the newest due slot is considered, and only inside the
catch-up window (default: one period, at most 12 hours). A missed slot is reported, never silently back-filled.

## Why the check is separate from the ticks

Another candidate's tick covers a stopped first box, but nothing covers every candidate being stopped.
`clock.py check` reads the fire log and the lease, so any box, a candidate or not, can say which slot was
missed. It exits 1 on a missed or failed slot and 2 when it cannot judge.

## Fire log layout

One file per job per slot day under `world/telemetry/`. Each own-cloud append rewrites the whole object, and
`locked_append_jsonl` snapshots the file into `.history`, so a small day file keeps both bounded. The family has
no snapshot-blacklist entry (the guard-2415 decision): the files are small and the snapshot store keeps deltas.

## Limits

- With the local storage backend the leases are files on one box, so a job with more than one candidate is
  refused there (a timer environment that lost its backend setting would otherwise fire on every box).
- The lease is per slot, so a run that outlasts its period can overlap the next slot. Keep `timeout_s` under
  the period.
- Done leases are never deleted. A store lifecycle rule on `coordination/clock/` would bound them; none is set up.
- The installer writes cron or systemd. Any other timer can run `clock-tick.sh`.
- The cron line sources `tick-env.sh` (PATH and agent) instead of carrying them: cron takes at most 998
  characters of a command (crontab(5); some versions cut the rest without an error), and a PATH alone can
  be longer than that.

## Cross-references

- guard-7851: recurring per-machine work belongs in the framework ticks
- guard-2415: append-only stores and history snapshots
- `core/scripts/s3_lease_store.py`: the conditional-write lease
