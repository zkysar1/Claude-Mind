# Rationale — the abandoned-claim lane (precheck 0.5b.23, g-306-445)

## The class

A goal can sit `status=in-progress`, `claimed_by=<agent>`, while NO live Body
holds it. Measured 2026-09-04: one critical-path goal sat that way from 16:26 to
20:17. On release it scored 21.45 — rank 1 of 1871, next candidate 14.93 — and
was claimed within 2 minutes. Two dependent goals waited behind it the whole
time, one of them for 7.3 days.

## Why the three existing claim tools cannot see it

Each name suggests coverage its predicate does not have (guard-6002; tree node
`enumerator-all-clear-boundary`):

| tool | predicate | verdict on an abandoned claim |
|---|---|---|
| `aspirations-clear-stale-claims.sh` | status is TERMINAL (claim residue self-heal) | reports 0 — an in-progress goal is not terminal |
| `claim-liveness-check.sh` | "is this claim still MINE" (guard-1151 supersession) | `LIVE` — `verdict()` returns LIVE on `status==in-progress and claimed_by==agent` and never reads `in_flight_bodies` |
| `claim-integrity-check.sh` | reconcile damage / partial field survival | clean — every field is intact |

None is wrong. The population falls between them, which is why this is a
separate lane rather than a widened predicate on any of the three.

## Why it is a separate lane from stranded-claim-sweep

`stranded-claim-sweep` is OWNING-AGENT-ONLY by design (it compares each claim's
`claimed_by_sid` against this process's `MIND_SID`). This class is fleet-wide:
the holder is usually another agent, so the owning-agent sweep cannot reach it.

## Both in-flight shapes are required

`in_flight` is REDUCER-owned — `team-state-in-flight.sh` stamps it only when the
box's running-session-id equals `MIND_SID`, and SKIPs for every other Body,
writing `in_flight_bodies.<sid>` instead. Reading only `in_flight` would report
every worker-Body-held goal as abandoned — the exact inversion the lane exists to
prevent (g-306-276; same defect g-306-160 repaired in
`goal-pickup-coordination-check.py`).

## Keep-safe direction (guard-4000)

Report is the CLI's default; the precheck lane has passed `--apply` since
2026-11-17 (claim take-back change 2). A release fires only when ALL FIVE hold
(the fifth is g-115-12932's):

1. no in-flight row of either shape names the goal,
2. `claimed_at` is older than `threshold_minutes` (default 180, matching
   `DEFAULT_REAP_STALE_MINUTES`),
3. the goal is non-terminal,
4. the team-state read was AUTHORITATIVE, and
5. the holder is not demonstrably alive: the body-heartbeat carrier of the
   claim's `claimed_by_sid`, read from the store of record, does not say
   `fresh-correct` (g-115-12932).

Condition 4 is load-bearing, not ceremony. The local tree is a read-through
cache under own-cloud (guard-980); a mirror read that came back thin shows zero
in-flight rows, which makes every claim in the fleet look abandoned. So an
unauthoritative read reports but releases nothing. This is also why the `.sh`
wrapper is required: only `_paths.sh` resolves `WORLD_PATH` from the per-agent
`local-paths.conf`, and the wrapper is the only thing that passes
`--authoritative` (g-115-6188 / guard-3864).

Condition 2 bounds a specific race: a Body between its claim write and its first
`in_flight` row write holds a REAL claim with no row yet. Measure that window
before lowering the threshold.

Condition 5 exists because 1-4 all read the in-flight rows, and a long worker run
whose `in_flight_bodies` row is missing or reaped meets every one of them. Measured
2026-10-20: `g-115-5399` was released at 08:54 and the SAME sid completed it at
09:05. A Body that holds TWO claims has ONE row, so its second claim meets 1-4 as
well (2026-10-25); on 2026-10-29 nine RELEASABLE rows all belonged to one live
session whose carrier read 14 minutes old. The carrier is read through the sweep's
own `_body_carrier_verdict` (`abandoned-claim-check.py` loads it by path), so the
verdict words and the judgement (`gates/body_hold.py evaluate_carrier`) are the
ones every other carrier door uses (`test_carrier_doors_agree.py`). Only
`fresh-correct` keeps a claim. `stale`, `absent`, `closed` and `fresh-wrong` permit
the release, but a not-live verdict read from the local mirror does not (guard-980:
the mirror lags), and neither does an unreadable carrier or a reader that raised;
those report and release nothing. A claim that records no `claimed_by_sid` has no
carrier to read, and conditions 1-4 decide it.

Release uses `--reason-kind progress` so notes survive — the motivating record
carried 219,496 chars of prior work.

## The apply path was dead on arrival, and the tests could not see it

Detection worked from the first live run; **remediation had never once fired.**
Three defects, all in the wrapper, all invisible to a unit-tested pure predicate:

1. `--reason-kind progress` was passed with **no `--reason`**.
   `aspirations-release.sh` refuses that shape (exit 1, *"the token types the
   reason; it does not replace it"*), so every release attempt failed — and
   `>/dev/null 2>&1` swallowed the message that says so.
2. The apply loop was gated on `$APPLY -eq 1 && $JSON -eq 0`, making
   `--apply --json` — the natural machine-readable form — a **silent no-op whose
   stdout was byte-identical to a dry run**.
3. `RELEASABLE_IDS` was emitted only in text mode, so even with (2) lifted the
   loop found no ids and reported *"nothing met all four keep-safe conditions"*
   over a report reading `releasable_count: 1`. The report and the action
   disagreed, and nothing said so. One `_emit_releasable` now serves both modes.

`test_abandoned_claim.py` had four passing tests throughout. They covered
`find_abandoned` — pure, dependency-free, correct — and nothing covered the
**production arg shape** of the script that acts on its output. That is
`guard-920` exactly, moved from tests to a wrapper. Checks 5-7 pin the shape:
`--reason` must accompany `--reason-kind`, apply must not be gated on output
mode, and the marker must appear in both.

Found and fixed 2026-09-05 (echo) on the lane's second live run, against
a real finding: `g-326-280` (HIGH) had sat `in-progress` under bravo's claim for
**63.9 h** with no in-flight row, while bravo was alive and in flight on a
different goal — the "alive agent holding an abandoned claim" case above, seen a
second time. `g-326-256` (HIGH) was deferred behind it on
`blocked_on_dependency`. Released through the fixed canonical path; **57,963
chars of notes survived** (outcome_note 7,216 + progress_note 50,747, both
byte-unchanged), which is the first end-to-end confirmation that
`--reason-kind progress` does what this section claims.

## Holder liveness and claim abandonment are independent

The lane's first live run found a claim 62h old with no row whose holder was
ALIVE (last_active 4m, own writer — not the guard-3604 cross-agent-clear false
positive). An alive agent can hold an abandoned claim: it moved on and left the
claim behind. So the predicate must NOT gate on holder liveness, or it would
miss exactly this case. Liveness is still worth reading before RELEASING — it is
input to the disposition, never to the detection.

Condition 5 (g-115-12932) is that reading, and it keeps the split: a row whose
holder's carrier is fresh stays in `abandoned` and prints as `hold` with the
carrier named, so the alive-but-moved-on case still SURFACES; only `releasable`,
and so `--apply`, honours the carrier. The cost is stated: an alive holder's
genuinely abandoned claim is no longer released by `--apply`. The holder releases
it, or the report goes to the claim's owner (digest 0.5b.23).

## The second class: the row outlives its holder (g-115-10920)

Everything above decides "abandoned" from the in-flight rows and skips a claim a
row accounts for. A Body that dies leaves its `in_flight_bodies` row behind, and
when the holder agent's reducer is down nothing else removes the row or the claim:

| reader | why it cannot reach the claim |
|---|---|
| `body_row_reaper` | decides only about the caller's OWN shard (a non-owner's write loses the shard merge), and keeps a row whose sid still holds a claim |
| `stranded-claim-sweep` | releases only `claimed_by == its own agent`; and `_scan_diary_text` (stranded-claim-sweep.py:756-790) keeps a claim when the diary holds ANY execution entry for that goal after the claim, with no upper time bound |
| goal selector | `SKIP_STATUSES` holds `in-progress`, so no claim-expiry ladder evaluates a worker's `--start` claim; `claim_timeout_hours` gates only the pending path (sig-51) |
| this lane, `find_abandoned` | `continue`s on any goal a row names: reads row presence, not carrier freshness |

Measured 2026-09-25: g-115-817 (a recurring inbox sweep, `interval_hours` 1.19)
was claimed 21:43:59 by a Body whose carrier froze at 01:16:09; the inbox went
unswept about 14.7 h, 96 keys were buried, and this lane read abandoned=0.

**Changed 2026-11-17 (claim take-back change 2; the owner asked that any agent
take back a dead holder's claim, read from the shared store).** The report-only
decision below is superseded for one narrow subset: `--apply` now releases a dead
holder's claim, and removes its row, when the holder's OWN carrier reads `stale`
in the store of record past the row reaper's 180 m bound, on an authoritative
team-state read. The three reasons below are answered, not dismissed: the lane
clears the row itself after an authoritative re-read; the broken-writer risk is
bounded by the reaper's bound instead of the claim threshold; and a wrong release
is bounded by the compare-and-set re-read, the announcement telling the holder to
re-claim, and notes that survive (`--reason-kind progress`). An `absent`, `closed`
or `fresh-wrong` carrier, a mirror read and a carrier under the bound stay
report-only leads, and for those the paragraph below still holds. Detail:
`claim-hold-evidence.md`.

`find_dead_holders` is the report for that class, as a SEPARATE function so the
first class keeps its contract (a claim a row accounts for costs no carrier read)
and its tests. It is REPORT-ONLY, by design, for three reasons. A release there
must also clear the row (otherwise every agent's partner_held_ids still hides the
goal); a stale carrier is also what a LIVE Body with a broken heartbeat writer
reads (check-team-state-before-silent rule 5, rb-3427: a signal that shares a
writer with what it measures cannot detect its own failure); and a wrong release
costs the holder's hours of work and a duplicate side effect. The actuator already
exists and is named on every row: `body-claims-release.py --agent A --sid S
--dry-run` releases every claim of that sid and clears its row. Two cheaper-looking
shapes were rejected: the selector admitting in-progress goals (its claim filter
excludes only foreign and sibling claims, so the goal a Body itself holds would be
offered back to that Body), and a fleet-scoped arm of the sweep (the same
wrong-release cost with no corroboration step).

What a row needs: a recorded `claimed_by_sid`; the row of the claim's own agent
under that sid names the goal (a reducer `in_flight` row naming it excludes the
claim, because a reducer has no Body carrier and would read `absent`); the claim
older than the threshold; and the carrier positively not live from the store of
record. Anything unjudgeable is silent but COUNTED (`dead_holder_unread`). `absent`
is a lead, not proof of death: a live session that never writes a carrier (an
owner-driven assistant session, rb-12963) reads `absent` too, and a row from before
g-306-349 may have no carrier at all (in-flight-row-carrier-predicate-gap); none of
the 9 live holders measured below was `absent`.

Measured on the live fleet 2026-10-31 over the full population: 22 claimed-open
goals, 19 whose own sid has a row naming them, 9 past the 180 m floor, and all 9
carriers `fresh-correct` (1.7 to 45 m old, authoritative reads): the lane reports
0, the correct answer for a healthy fleet. With the reader injected: one simulated
death gave exactly that one row, every holder dead gave 9 of 9, a mirror-read
not-live verdict gave 0 reported and 9 unread, and `find_abandoned` on the same
inputs gave 0 in every case.

For the g-115-817 shape the earliest report is the carrier's staleness window: the
carrier froze at 01:16:09, the 100 m window (`DEFAULT_CARRIER_FRESH_MINUTES`) expires
at 02:56, which is 1.40 x the goal's interval after the last proof of life; the claim
was already 3 h 32 m old at the freeze, past the 180 m floor. That leaves 42.8 min
of the 2 x interval (142.8 min) for the lane to run. NOT established: how often the
deferrable battery runs this lane (measured at 4 of 14 iterations on one box before
g-115-8001; not re-measured), and a Body that dies inside the first 80 minutes of a
claim is reported only once the floor passes.

## Trace

g-306-445; guard-6002, rb-10174; g-306-438 (sibling: vanished-goal phantom
rows); g-306-191 / g-306-412 (the reaper this complements); board
`msg-20260904-202041-alpha-5486`, `msg-20260905-000140-echo-5607`.
Second class: g-115-10920 (origin g-115-817; rb-11888, rb-12958, rb-100338).
Implementation: `core/scripts/_abandoned_claim.py` (pure predicates),
`abandoned-claim-check.py` (CLI), `abandoned-claim-check.sh` (wrapper);
tests `core/scripts/tests/test_abandoned_claim.py`.
Claim take-back change 2 (2026-11-17): `claim-hold-evidence.md`; tests
`core/scripts/tests/test_abandoned_claim_apply.py`.
