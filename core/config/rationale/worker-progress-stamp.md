# Rationale: Worker Progress Stamp

Referenced from `core/scripts/body_progress.py`, `core/scripts/heartbeat-tick.sh`,
`core/scripts/worker_stall.py` (`classify_body`) and `core/scripts/tests/test_body_progress.py`.
Why a worker Body's heartbeat carrier carries a progress stamp, why the idle verdict has the shape
it has, and what it does not catch (g-115-11084).

## Why a fresh carrier cannot say a Body is working

`heartbeat-tick.sh` runs on every tool call and, through `interruptible-sleep.sh`, every minute of
every pause. So the carrier's `ts` proves a Body is TICKING. It says nothing about whether the Body
is doing anything. On 2026-09-25 a worker Body idled about 24 hours with no claim while its carrier
stayed fresh (the incident g-115-11084 was filed for); `classify_body` cleared it on freshness, as
designed, and nothing alerted. The freshness test is right for what it was built for (a dead Body
stops ticking). It is blind to the other failure: alive and idle.

The missing signal is a second timestamp that only a Body's own acts move. The tick publishes it as
`last_progress_at` (with `last_progress_kind`), and `classify_body` reads the two together.

## Why a stamp file, and why these four acts

The stamp is one line, `<timestamp> <kind>`, in `sessions/<sid>/body-progress`, written only by
`body_progress.py`. The tick READS it in bash (no fork, since the tick is the per-tool-call hot
path) and publishes it. One writer means one definition of the format, and
`test_the_carrier_publishes_what_the_writer_stamped` has the tick read what the writer wrote, so
the two cannot drift apart unseen.

The acts are the ones that change the state of a unit by the Body's own hand:

| Kind | Why it is progress |
|------|--------------------|
| `claim` | The Body took a goal. Stamped in `_post_claim_effects`, the fold both orchestrators share. |
| `release` | The Body handed a goal back. Without it a unit held for hours and then released leaves the claim's stamp old, and the now-claimless Body reads idle until its next claim. A release the daemon KEPT (another session holds the claim) changed nothing and stamps nothing. |
| `close` | The Body finished a unit. Stamped in the tail of `do_verify`, which only a close that wrote its status reaches, and not on a drained close (that closed another session's unit). |
| `resume` | A parked Body came back. `parked_at` is cleared on resume, so nothing else survives to say it is awake. The resume stamps AND mirrors into the carrier in one atomic write, so no peer reads `active` beside the pre-park progress. |

When no stamp exists the tick falls back to the manifest's `started_at` (kind `start`), and when both
exist it publishes the later. A Body that never claimed is judged from its start, never from nothing,
and a stamp left by an earlier incarnation of the same session dir cannot outvote a newer start.

The writer never creates the session dir: `/start` owns it, and inventing one for an unbound SID is
what the path-resolution L1 rule refuses. No dir means no stamp, and the tick's fallback applies.

## Why the verdict is a conjunction, and the false alert each term avoids

`idle_no_progress` needs ALL of: a fresh carrier, no live claim, role `worker`, `body_state`
`active`, and progress older than the threshold. Each term exists because dropping it condemns a
Body that is fine:

- **No live claim.** A Body inside a unit is working, however long the unit. A LIVE Body that holds
  one goal too long is `BodyHoldCapProbe`'s class (g-115-12671), not this one.
- **Worker role.** The reducer's loop and an observer session have no claim cycle of their own to
  judge by this stamp.
- **`active`.** A parked Body is asleep by design (the park orbit owns it, and `stalled_parked`
  covers one parked past the cap), and a closed Body finished.
- **Known progress.** A carrier from a writer that predates the fields publishes neither a role nor
  a number, so the Body is not known to be a worker and has nothing to judge. It is left unjudged and
  COUNTED in `role_unknown`; a stated worker whose progress could not be read is counted in
  `progress_unknown`. Both counts cover the fresh, active, claimless carriers, the Bodies this
  verdict is about, so a fleet of old writers cannot pass for a fleet with nothing wrong (guard-3489).
- **Past the threshold, exclusive, 120 minutes.** It must exceed the 60-minute freshness window
  (rb-2777): a threshold under it would condemn Bodies before freshness had time to clear them. It
  also clears a long legitimate gap between units.

A stale carrier is not judged on this axis at all. It keeps its old verdicts (`stalled_with_claim`,
`stalled_no_close`, `stale_no_claim`, ...).

## Why the claim map has to be authoritative

"Holds no claim" is what condemns this Body, and a claim map that is unreadable, or only a
read-through mirror, reads a live claim as absent. That is the opposite of every other verdict's claim
join, where a missing claim can only SUPPRESS an alert (guard-980). So when `claims_read_via` is not
`authoritative` the idle verdict is withheld (the Body reads `alive`) and counted in
`idle_unjudged_claims_untrusted`.

## What the coverage counts say

`scan()` reports, beside the alerts, how much of the population the idle verdict could judge. Over
the fresh, active, claimless carriers: `progress_known` (a stated worker with a readable progress
number), `progress_unknown` (a stated worker without one) and `role_unknown` (no role stated).
Separately, `idle_unjudged_claims_untrusted` counts a Body the verdict would have condemned and
withheld because the claim map was not an authoritative read. `alerts: []` over all-zero counts
judged nobody.

The first version counted only stated workers. On 2026-10-29 it read 0 / 0 beside 4 fresh, active,
claimless carriers from writers that predate `role`, none of them judged: the all-clear shape
guard-3489 exists to prevent, in the field built to prevent it. `role_unknown` closes that. A
persistent non-zero is a box that has not pulled the new tick (a live Body restamps every cycle),
and a dead Body's carrier is stale, so it is not counted. The counts are report fields and not
alerts, as `state_unknown` is: during a rollout every box reads non-zero until it pulls, and a flag
that fires constantly stops being read.

## Why the join is keyed by (agent, sid)

A carrier is identified by both. One sid was measured shared by two agents (193 live carrier rows over
192 distinct sids, 2026-10-29, g-115-9882), and the sid-only join answered one Body's claim for its
namesake, so the namesake was never judged on its own. `read_claim_pairs_union` keys claims
`(claiming agent, sid)` and `_claim_for` resolves a Body by its pair. A claim record with no
`claimed_by` is keyed `(None, sid)` and matches every agent, as the sid-only join did, so the change
can only NARROW a join and never loses a claim the old join saw. The sid-keyed `read_claims_union` is
left alone: the row reaper, the stranded-claim sweep and orphan repair are its callers.

## What it does not catch

- **Claim/release spin.** A Body that claims and releases in a loop keeps its stamp fresh, so it is
  never idle by this definition. Not detected here.
- **The window after an act, before the next tick.** After a release or close that follows a unit
  longer than the threshold, the carrier keeps the old progress until the next tick publishes the new
  stamp. The tick runs per tool call, so the window is seconds, but a probe landing inside it reads
  idle; the next probe clears it with `worker_stall_cleared`. The resume path has no such window
  (it mirrors in the same write).
- **Rollout: a Body whose last act predates the new code.** Its acts left no stamp, so until its
  first new-code claim the tick publishes its `started_at` as progress. A Body that started hours
  ago, ran units on old code and sits claimless between two units reads idle from its first
  new-code tick until its next claim, which is one cycle's preamble. A probe landing in that
  window raises `worker_stall` and the next probe clears it. Nothing is filed, and it happens at
  most once per Body.
- **A wedged Body that holds a claim.** `BodyHoldCapProbe`'s class.
- **The probe's `prev` memory is keyed by the 8-character sid.** A colliding pair can flip-flop and
  re-alert every tick. That is a g-115-9882 site this change does not touch.
- **g-115-9882's other outcomes** (the sibling readers `reducer_promotion` and `fleet_config_parity`,
  and the `rows=N beside distinct_sids=M` diagnostic) stay open. Only the scan join is fixed here.
- **The close seam is pinned by text, not by a run.** `do_verify` needs the daemon, so
  `test_body_progress.py` pins the call, its guard, its fail-open tail and its position. A later
  early `return` between the status write and the tail would not be seen.

## Probe cadence (the between-runs window)

`WorkerStallProbe` runs on the reducer, once per iteration tick from `iteration-close.sh`. The latest
an idle Body is flagged after crossing the threshold is therefore the threshold plus one reducer
iteration, and a Body that idles for the threshold and resumes inside one iteration is never flagged.
That is the intended trade: this verdict looks for a Body idle for hours, not minutes. If the reducer
is down nothing runs the probe at all, which is true of every verdict it raises.

## Cross-references

- `core/scripts/worker_stall.py` (`classify_body`, `scan`, `read_claim_pairs_union`, `_claim_for`),
  `core/scripts/agent-watchdog.py` (`WorkerStallProbe`: one summary sentence per alerting verdict)
- `core/scripts/body_progress.py`, `core/scripts/heartbeat-tick.sh`, `core/scripts/body-manifest.py`
  (`resume_body`, `_mirror_state_to_carrier`)
- `core/scripts/tests/test_body_progress.py`, `core/scripts/tests/test_worker_stall.py` (mutation
  proof recorded in both headers)
- rb-2777 (threshold above the freshness window), guard-3489 (coverage beside the alert count),
  guard-980 (the claim map's direction of error), guard-4180 (every alerting verdict needs its own
  sentence), guard-4166 (positive control and mutation proof)
- g-115-9882 (the (agent, sid) join), g-115-12671 (`BodyHoldCapProbe`)
