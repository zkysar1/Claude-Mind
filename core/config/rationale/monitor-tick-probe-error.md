# Rationale: Monitor-tick probe-error outcome and the detector-dark goal

Referenced from `core/scripts/monitor-tick.py` (the E4 block in `run_tick`) and
`core/config/monitor-probes.yaml` (`error_exit_codes`). Why a probe's own "I could
not measure" exit code is recorded apart from "clean", and why N of them in a row
file one goal.

## Why a probe-error is its own outcome, not a kind of clean

A probe with a richer exit contract (0 = clean, 1 = trip, 3 = probe error) lists the
probe-error code in `clean_exit_codes` for a good reason: a fault in the probe's own
read path (transport, credentials, scan limits) must never be filed as "the watched
thing is broken", because that noise is how a real trip gets ignored. The same
listing made the fault invisible. monitor-tick recorded every clean-listed code as
`last_outcome: clean`, so a probe that exited its error code on EVERY run read as a
healthy detector for ever.

That is the shape guard-6347 names: a catch-all bucket that correctly retries for
ever never escalates a detector that has never once succeeded, because
never-succeeded and succeeded-before-now-failing render identically. Its sibling is
guard-963 (a roll-up must not read healthy when nothing was verified), and rb-8330
states the design rule: a detector's failure mode must be distinguishable from its
own alarm. The fix sits at the caller, as guard-6347 prescribes, not in each probe
script. A probe cannot report its own absence, and the registry is the one place
that already says what each exit code means.

`error_exit_codes` keeps the property that motivated the clean-listing (the code
never trips) and adds the three that were missing: it is recorded as
`last_outcome: probe_error`, it is listed under `probe_errors` rather than `clean`
in the tick result, and it counts toward a streak.

## Why the field is a union with `clean_exit_codes`, not a subset of it

A subset rule ("every error code must also be clean-listed") has two failure
shapes, and both are silent: a code that is only in `error_exit_codes` would either
be refused at load, or fall through to the default "any code not clean-listed
trips" and file the very noise the field exists to prevent. Union semantics have
neither. Listing a code in `error_exit_codes` alone is enough and is non-tripping;
listing it in both (as the live row does, to keep the history legible) means the same
thing. The precedence in `run_tick` is: launch failure, error code, clean code,
timeout sentinel, trip. An explicit declaration therefore beats both the clean
listing and the timeout convention. Exit 0 is removed from the set whatever the
registry says: it is the measured clean verdict, and a probe cannot declare its own
success to be an error.

A malformed value (not a list of ints) is surfaced in `result["errors"]` and ignored,
so its codes keep their old meaning. Failing open to the old behaviour is the safe
direction here, and the error line keeps it from being silent.

## Why a streak of three, and what counts toward it

One probe error is the expected transient, and the interval gate already retries it
on the next due run. What the old behaviour could not do was escalate a permanent
one. The streak counts consecutive DUE RUNS of that probe, not tick invocations, so
the time to darkness is `PROBE_ERROR_STREAK x interval_hours` at the least.

Three is a module constant, not a registry field. No probe needs another value
today, and a per-probe override would be a second knob with no second user.

A measured verdict (a clean-listed code, exit 0, or a trip) ends the streak and
stamps `last_measured_at`. A timeout or a launch error is not one. It did not
measure, and it is not the probe's declared error code, so it neither extends the
streak nor resets it: a probe that alternates between timing out and exiting its
error code is still dark, and resetting on the timeout would let it hide.

The streak lives in four per-probe state keys: `consecutive_probe_errors`,
`probe_error_since`, `dark_filed_at`, `last_measured_at`. `run_tick` rebuilds each
probe's entry every tick, so these are carried from the previous entry by hand. They
are written only for a probe that declares `error_exit_codes`, and the
`probe_errors` result key is created lazily, so the state and the result of every
other probe are unchanged (pinned by test).

## Why one goal per streak, and why its id carries the streak's start

The converter suppresses a re-file when any open goal's text names the probe id or
the origin signal, and when a COMPLETED goal carries the exact origin signal
(g-115-3048). Filing under the probe's bare id would therefore be swallowed by any
open goal that merely mentions the probe, and, once the first dark goal was
completed, would be swallowed for ever after. A dedup key must be stable within one
event and distinct across recurrences (rb-5101), and a dedup that is a lease needs a
release path (guard-3419).

So the dark goal is filed under the derived id
`<probe-id>-detector-dark-<streak start>`. It is stable for the life of the streak,
so a deduped or retried attempt cannot file twice, and it differs for the next
streak. Its title and text come from the tick (`record_description` in the
converter), because the trip text ("TRIPPED ... investigate the tripped condition")
would say the opposite of the truth. The goal is about the probe's own read path,
not the condition it watches (guard-3724: a streak with no success is the probe's
wiring, not the component).

The signal's prefix is `investigate`, not the registry's `origin_signal_prefix`. The
origin-signal gate keeps a signal only when it starts with a sanctioned prefix, and
otherwise re-derives one from the title (`Investigate: <text>` gives
`investigate:<text slug>`, capped at 60 characters). `monitor-probe` is not
sanctioned. A re-derived signal reads the same for every streak of a probe, so the
streak's start would never reach the store, and the converter's exact-signal checks
would compare a supplied signal that is never stored. A test that captures the
supplied signal cannot see this; the gate's own validator can, and
`test_the_dark_goal_signal_is_one_the_origin_signal_gate_keeps` asks it. Measured
against the gate module (no goal filed by this converter exists in this world to read
back): the registry prefix gave `investigate:detector-dark-probe-<probe>-returned-its-pro`
for two different streaks, and the `investigate` prefix kept
`investigate:<probe>-detector-dark-<start>` for each.

`dark_filed_at` is set when the goal is filed or deduped, so later dark runs do not
re-attempt. When filing fails, it is not set: the next run retries, and the failure
is a line in `result["errors"]` rather than a swallowed exception.

## Why a launch error has its own streak (g-374-1158)

A probe whose script is absent never runs, so it cannot return a probe-error code, and
since g-374-600 that case is the log-only `launch_error` outcome instead of a trip. A
detector that has never once measured then read as quiet: the retry-forever shape of
guard-6347, reached by the other door. The tick counts consecutive `launch_error`
runs and, at `PROBE_ERROR_STREAK`, files one goal about the probe's own wiring. It is
a separate streak with its own keys (`consecutive_launch_errors`, `launch_error_since`,
`launch_dark_filed_at`), for two reasons: the probe-error block runs only for a probe
that declares `error_exit_codes`, and a probe that has both failure modes would
otherwise share one counter and one filed-stamp.

Any run whose script LAUNCHED (a clean or tripped verdict, a probe-error, a timeout)
ends it. That differs on purpose from the probe-error streak, where a launch error
neither extends nor resets: here the question is whether the script can start at
all, and a run that started has answered it. The keys exist only while a streak runs,
so a probe that always launches keeps the exact entry shape it had.

The goal is filed through the same converter as any trip, which files into the probe's
`target_asp` while that is a live aspiration and into this world's escalation target
otherwise (g-374-1157). The probe-error goal and this one therefore both land in a
deployment that lacks the registry's aspiration, which was the 404 that making a
missing script a trip once caused. Its derived id is
`<probe-id>-launch-dark-<streak start>`, for the reasons in the section above. Making
a missing script a trip again stays out of scope: it is the falsely-alerting side of
guard-6047, and a deployment that never carried the script would alert on every tick.

## Known limits (accepted)

1. While a dark goal is open, a real trip of the same probe dedups against it. The
   converter's text check is the one that makes any open goal naming the probe
   suppress a re-file, and the dark goal names it. The window is the dark goal's
   open life. The work that closes it is making the probe measure again, which is
   when the next due run shows the trip. Not mitigated in code.
2. Closing the dark goal while the probe is still dark files nothing new. The tick
   waits for a measured verdict to end the streak, then for a new streak to reach
   the threshold.
3. The registry row for a live probe is deployment-owned state in a framework path,
   so adding `error_exit_codes` to it is one more line to hand-restore wherever the
   file is held back at promotion (the existing hazard recorded in the registry header).
4. The same gate re-derives the signal of every goal the converter files for a TRIP,
   so the registry's "origin_signal = <prefix>:<probe-id> (drives dedup)" does not
   hold in the store. The converter's exact-signal checks do not see its own trip
   goals; its text check still sees an open one (the trip text ends with a "Dedup
   origin_signal:" line). Not changed here: sanctioning the registry prefix would
   also make the completed-twin check (g-115-3048) match, which suppresses a later
   trip of a probe whose earlier goal was completed (the shape of guard-3419).

## Why a world's own probes stand in the world's registry

The core registry ships with the framework to every world. Until g-306-916 it also carried two rows whose
scripts live in one world's `world/scripts/`. In every other world such a script can never launch, the launch
streak counts that as a detector that went dark, and the world files a HIGH goal about a check it never had.

The streak is right and stays as it is: a script that is missing in the world that registered it is a real
fault, so it must not learn to pass over absent scripts. The list was wrong. A row belongs where its script
lives: `core/config/monitor-probes.yaml` for scripts under `core/`, `world/config/monitor-probes.yaml` for a
world's own. monitor-tick runs both lists, and `test_monitor_tick.py` refuses a core row whose script does not
ship with the framework.

## Cross-references

- guard-6347 — a retry-forever catch-all never escalates a detector that never once succeeded; the caller is where it is fixed
- guard-963 — a roll-up never reads healthy when nothing was verified
- guard-3419, rb-5101 — dedup keys: stable within an event, distinct across recurrences, with a release path
- guard-3724 — a streak with no success is the probe's own wiring, not the component
- rb-8330 — a detector failure mode must be distinguishable from its own alarm
- g-115-3048 — the completed-twin exact origin-signal dedup in `monitor-finding-convert.py`
- `core/scripts/monitor-tick.py` — `PROBE_ERROR_STREAK` and the E4 block
- `core/scripts/monitor-finding-convert.py` — `build_record` (`record_description`) and `is_duplicate`
- `core/scripts/gates/origin_signal.py` — the sanctioned prefixes and the title re-derivation
- `core/config/monitor-probes.yaml` — the `error_exit_codes` schema line and the live row
- `core/scripts/tests/test_monitor_tick.py` — the E4 section pins each decision above
