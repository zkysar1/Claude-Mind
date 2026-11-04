# Rationale: A recorded provider reset keeps a blocked Body's claim

Referenced from `core/scripts/gates/body_hold.py` (module docstring) and
`core/scripts/body_block_stamp.py`. Why a Body whose provider is refusing its requests keeps
its claim through the stranded-claim sweep, what the record costs, and the options that were
rejected (g-115-12841).

## The measured problem

Fourteen of fourteen sweep releases measured on 2026-10-17 and 2026-10-18 read a carrier 108.3
to 195.2 min stale against the 100 min window. The silences ran 171 to 211 min, were aligned
across boxes, and the Bodies resumed 5 h apart, the length of one provider window; each
released Body was alive and resumed. Every writer of the carrier runs on a tool call (the Bash
pre-hook, the post-tool presence tick, the cycle-top tick, the sleep helper's per-minute tick),
and a Body whose provider refuses its requests makes none. A released claim returns the goal
to the queue, where a second Body can take it while the first, alive, resumes onto a claim it
no longer holds.

## What the transcript records (read, not inferred)

A refused request lands in the transcript as a synthetic assistant row with
`isApiErrorMessage: true`, `error: rate_limit`, `apiErrorStatus: 429` and a `quotaLimits`
object carrying `status: rejected`, `resetsAt` (an epoch) and `rateLimitType` (`five_hour`,
`seven_day`). The StopFailure hook fires on it: one session's crash marker was written at
15:03:31 on 2026-11-01 (g-115-12841), the second of two such rows (15:03:28 and 15:03:31).
That marker reads `unknown`. The hook looks for `error.error_type`; the payload's real shape
was never logged, so why it misses is not verified. The recorder reads the transcript row and
does not depend on the payload's error.

Three consequences shaped the design. The wait produces no further rows: that session held
three `resetsAt` rows in all, so there is no stream of retried turns for a keepalive to ride.
The recorded reset is an upper bound on the silence and not a prediction of it: that session's
next user row landed 13 min after the rejection, nearly 13 h before the reset it named, and
the transcript does not say why. A second sample, on 2026-11-03 (g-115-12841): a `seven_day`
rejection at 03:24:10 UTC named a reset at 18:00 UTC on 2026-11-06, 86.6 h ahead, and the Body
that received it made its next tool call 5 h 37 min after the hook fired, three days before that
reset. The recorder's parser, run on that transcript at the hook's time, returns that reset and
`seven_day`; whether the live hook stamped the carrier was not observed, because the first tick
after the wait rewrote it. And a window can be the weekly one: a 2026-09-28 rejection named a
reset on 2026-10-03.

## Why record the reset and not widen the window (option C)

The window has to stay below the 120 min foreign-session grace or the grace becomes
unreachable, and the measured silences run from 171 to 211 min, and in the 2026-11-03 case to at
least 337 min. Widening it to cover the longest of those would change the dead-holder recovery
of EVERY holder, from about two hours to more than five and a half, to cover one class, and it
would still not cover a weekly window. The record costs only the blocked Body's case.

## Why not a supervisor keepalive (option A)

rb-4589 is right that liveness should be emitted by a supervisor and not piggybacked on a
discretionary step, and a keepalive tied to the Body's process would cover the sub-agent wait
as well. It is also larger than this goal: the process carries no session id in its arguments
(it is started as a bare `claude` command), so a supervisor has no process-to-session map;
rb-12975 requires the keepalive to stop at Body close; rb-1509 requires it to gate on owner
liveness; and a keepalive for a process that is alive but wedged would hide the Bodies the
48-hour hold alert exists to surface. It stays open as the answer for the class this does not
cover.

## Why not let a resumed Body re-claim its goal (option D)

By the time the Body resumes the goal has been selectable for hours, and another Body may hold
it. D repairs the harm after the fact; the record prevents it. D is still worth having for a
Body that dies and returns, and is a separate goal.

## What the record costs

A Body that dies while blocked keeps its claim until the reset it recorded plus the 100 min
window. For a five-hour window that is at most six hours and forty minutes after the block
began; for a weekly window it is at most `MAX_BLOCK_HOURS` (8 days) and 100 min. The
2026-11-03 rejection is that case: had its Body died at 03:25 UTC, its claim would have held
until 18:00 UTC on 2026-11-06 plus 100 min, which is 19:40 UTC, 88 h 15 min later (g-115-12841).
Without a record the same dead Body loses its claim at the 120 min foreign-session grace. A
hold that long is past the 48-hour cap, so the watchdog's hold-cap probe files its Investigate
goal and someone acts on it: the same trade the 48-hour alert already makes for a live Body
that never finishes.

Every refusal path returns today's verdict: an unparseable stamp, a reset not after the moment
it was recorded, a record older than the carrier's last tick (a Body that ticked after
recording was no longer blocked), and a record reaching further than `MAX_BLOCK_HOURS`.

## Why the record sits on the carrier

Six doors judge the carrier through `gates.body_hold.evaluate_carrier` (g-375-50): the goal
selector, the claim endpoint's stale and absent-row paths, the sweep, the abandoned-claim
lane, the watchdog's hold-cap probe and the pace forecast. A second file would need each of
them taught to fetch it, and they would drift. The carrier is already published for a worker
Body through the daemon endpoint that admits exactly the caller's own carrier, and the tick
rewrites it whole, so the next tick after the wait clears the record with no code of its own.
The recorder never writes `ts`: a refreshed `ts` would claim a tick that did not happen.

## What was not changed

`worker_stall`'s peer-side probe still reads a blocked Body as stale. Detection outranks
attribution, and a Body waiting on its provider is stalled, whatever the reason.

A worker main blocked inside a sub-agent task (one measured, carrier 123 min stale) involves no
provider reset and is not covered; it needs a different signal.

The crash marker still types a rate-limit event `unknown`.

## Cross-references

- g-115-12841 — the goal; its title carries the 14-of-14 measurement
- g-375-50 — one carrier verdict for every door
- g-115-6936 — the 100 min window and why it sits below the grace
- g-115-12671 — the 48-hour cap as an alert and not a release
- g-115-12312 — a candidate for a wider usage-limit recorder, left open
- g-115-14079 — outcome 3 of the goal: the reading of the first 14 releases once the record is
  live, against the 14 of 14 measured before
- rb-4589, rb-12975, rb-1509 — the keepalive constraints above
- `core/scripts/tests/test_body_block_stamp.py`, `test_body_hold.py` and
  `test_stranded_claim_sweep.py` — the fixtures for the record and its refusals
