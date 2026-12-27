# Rationale: Strategic Scan World Snapshot

Referenced from `core/scripts/strategic_scan_world.py`, `core/scripts/strategic-scan-world.sh`
and `.claude/skills/aspirations-strategic-scan/SKILL.md` Step 0.5 (g-115-10714). Why five of the
scan's phases are computed once per fleet cadence window and read by every agent, why the
result is a time-bounded snapshot and not a claim, and what deliberately stays per-agent.

## Why compute once

The scan's cadence key, `last_strategic_scan`, is a per-agent working-memory stamp and
`strategic_scan.hours_cadence` is 4, so each of five agents fires on its own clock. Their
inputs are not per-agent: the tree index, the node front matter, the shared aspirations
queue and reasoning-bank utilization are the same for everyone. One answer was computed N
times, each time by an analyzer the agent wrote by hand first.

Measured 2026-10-27 on a Linux fleet box (`uname -r` 6.8.0-142-generic), by grep on the
row header of `world/readings/strategic-scan-readings.md` (never a full Read, guard-6467):
311 header rows in all, 16 dated 2026-10-25 and 14 dated 2026-10-26, 109 over the eight
days 2026-10-19..26 (13.6 per day). The seven most recent rows (2026-10-26T21:0x through
2026-10-27T03:2x, written by five agents) report the same S2a result to within one node:
26 or 27 stale EXPLORE nodes of 91-93, one structural member (`adoption-strategy-patterns`).
The 00:4x row says of itself that it reproduces the 00:1x row "to the digit". The goal that
asked for this counted 14 rows in a single day, 2026-09-23.

A reused result can be up to one window old. That costs at most what the rows themselves
show moving between consecutive passes (one node in S2a, two in the EXPLORE total), and each
agent's own previous pass was already up to a window old.

## Why these five phases and no others

| Phase | Reads | Scope | In the snapshot |
|---|---|---|---|
| S1 | the sensors this agent's compact selects, counted in every agent's store | agent | no: the selection is per-agent (the census reads the fleet, g-115-3215) |
| S2a | tree index + node front matter | world | yes |
| S2b | tree index | world | yes |
| S3 axes 1, 1b, 2 and S3c | shared aspirations queue | world | yes, on the WORLD queue only (below) |
| S3b | this agent's Self | agent | no |
| S4a | tree index | world | yes |
| S4b | reasoning-bank utilization | world | yes |
| S4.5 | silent-gap registry | world | no: its own script already dedups (each of the seven most recent rows reports the same 2 suppressed gaps) |
| S4.6 | box-local diary slices | box | no |
| S5 | routing and the `last_strategic_scan` stamp | agent | no (guard-155) |

The one per-agent term inside S3 is the private queue that the per-agent compact adds to
`n`, which made the figure a function of who asked (rb-12853). Measured here: the world-only
count is 3,971 against 4,000 in the merged count of the 03:2x row, a 29-goal gap, so the
axis-2 share reads 77.5% on the world queue and 76.9% on the merged one (asp-115 holds 3,077
in both). Consequence: `n` in a snapshot is not comparable with an older row that includes a
private queue.

## Why a time-bounded snapshot and not a claim

The tempting design is "the first agent claims the scan and the others skip while the claim
is held". That is a lease, and tree node `detector-dedup-lease-without-release` records what
a suppression with no release path does: the first suppression is the last. A claim keyed on
an open goal or an `origin_signal` stays closed for as long as that goal stays open.

A snapshot has no holder. It is an immutable observation carrying its own `computed_at`, and
whether it may be reused is a pure function of two things: its age against
`strategic_scan.hours_cadence`, read at run time, and the thresholds it was computed with
(`MEANING_KEYS`: staleness days, subtree staleness days, concentration threshold). The window
itself is deliberately not in that set, so editing the cadence expires a good result instead
of orphaning it. No goal id and no `origin_signal` enter the decision. Release is by time
alone: at age >= window the state is EXPIRED and the next `ensure` recomputes.

Age is read from `computed_at` inside the file, never from mtime, so the merge handler writing
a winner cannot extend the window (guard-1871). A snapshot dated more than five minutes
ahead of the reader is INVALID, because a fast peer clock cannot be told from a corrupt stamp.

## Why the cadence stamp stays per-agent

guard-2585 asks for the scope of the artifact a guard TESTS and the scope of the effect it
PRODUCES. Before this change the test was agent-scoped (the stamp) and the effect
world-scoped (the readings), the "test box-local, action fleet-wide" direction in that
guard's hint: every agent fires independently and the work happens N times while each
agent's own log looks correct. The cure moves the world-scoped effect behind a world-scoped
test (snapshot age) and leaves the agent-scoped test guarding the agent-scoped effects (S1,
S3b, S4.6, S5 routing).

Keying the stamp on the snapshot would invert the defect into the guard's primary direction:
one agent's snapshot would satisfy the predicate for everybody, and the per-agent phases
would stop firing on the others, silently, and more reliably the healthier the fleet. So the
script never writes or gates `last_strategic_scan`; an agent that reads a REUSED snapshot
still runs its own S1, S3b, S4.5, S4.6 and S5.

## S5 stamp

The comment that sat above the `last_strategic_scan` write in the skill's Phase S5 until
item 485 (LLM-reduction inventory). The skill keeps the two instructions (write the stamp
even when skipping the phase bodies; it is the single writer, through the verified
wrapper) and points here for the history, copied word for word:

```
# Single-writer cadence stamp: reaching S5 means the scan ran end-to-end
# (signals were collected in S1-S4) regardless of whether any fired.
# Read by orchestrator Phase 1.5 AND strategic-scan-cadence-check.py (precheck
# 0.5e). ⚠ NOT WRITING IT RE-ARMS THE CADENCE EVERY ITERATION — it does NOT
# disable it (`:139` exit 0 = FIRE when unset; a stale stamp fires too, `:6`).
# This line asserted the opposite until 2026-08-27, measured after the scan
# fired 3x running on deferrals that never reached S5 (guard-3503: reason was
# false, conclusion survives). **SKIPPING THE PHASE BODIES? WRITE THE STAMP
# ANYWAY** — the one irreducible action here. Trace: world/readings/strategic-scan-readings.md.
# Routed through verified-wm-set.sh (write -> read-back -> assert -> retry-once)
# so a silent drop FAILS LOUD instead of re-firing the scan every iteration
# undetected (g-115-1416; the bare write form dropped a stamp 2026-06-13). This
# stays the single writer of the slot (guard-155); the verified wrapper only
# hardens the write mechanism, it does not add a second writer.
```

## Why a fenced writer and a merge handler

A shared multi-writer JSON with no merge handler is write-class (b), fence-only
(`governed-store-write-classes.md`): two boxes landing a write in the same minute leave a
both-diverged file that every sweep skips. `cost-snapshot.json` paid for exactly that with
539, 300+ and 1,633 consecutive sweeps. Both cures are applied:

- The writer uses `_fileops.locked_modify_json`, which refreshes and reads INSIDE the cycle
  and retries on conflict. A snapshot a peer landed while this agent computed is KEPT when its
  `computed_at` is not older than ours (outcome REUSED-PEER).
- `merge_strategic_scan_world_snapshot` returns the newest `computed_at`, as the winner's own
  bytes. An unparseable side sorts oldest; an equal stamp falls to a raw-byte compare that is
  a function of content, not of local-versus-remote role (guard-907).

guard-1816 reserves merge handlers for stores with no removal path a union would resurrect.
This store is a snapshot, not a record set: one script rebuilds the whole object, there is
nothing to union and nothing to resurrect, and a stale write loses to a newer one by
construction. The decision is recorded in `governed-store-write-classes.md`, as that guard's
step 4 requires.

A torn existing file raises from `locked_modify_json`. The test suite found that, left alone,
every later publish would fail against it forever, so `publish_snapshot` falls back to
`locked_write_json` on that error and the fresh snapshot replaces the torn one.

## Why every control gates publication

A confident wrong number in a shared artifact is worse than N honest recomputations: the
S2a detector has read a confident zero by three independent mechanisms (skill S2a). The
script runs ten controls on every pass and publishes only when all pass: tree total equals
node count, EXPLORE count nonzero, S2a opened files equal stale nodes, the trigger parse did
not return the literal token `type`, S2b children key present, S4a reached nodes equal total,
S3 corpus complete, active and pending counts nonzero, aspiration ids present. A failure
exits 2 and writes nothing; the skill then runs the phase bodies by hand, which stay in the
skill as the specification the script implements.

## Why --record

Item 373 of the LLM-reduction series. Every scan (289 loads in the 30 days to 2026-12-20) the
model copied the printed LEDGER BLOCK or LEDGER LINE into
`world/readings/strategic-scan-readings.md`, which first needed a read of a ledger too large to
read whole, and typed the S3c figures into `portfolio_health_signal`. The script had already built
both. `ensure --record` writes them after the report, which is unchanged:

- The entry goes to the ledger in the `readings` folder of the same `_paths.WORLD_DIR` the
  snapshot uses, as the same text under the same dated heading, after one blank line. The write
  is `locked_modify_json`'s cycle for a text file: the file's lock, a refresh and read inside the
  cycle, an atomic write through the backend, the conflict retry, then a read-back. Under the
  remote backend a peer's concurrent append therefore meets `merge_readings_ledger`, which unions
  two tails that each open at a dated heading (g-115-14076).
- The existing bytes are kept: read as bytes, written with no newline translation, the entry in
  the file's own line ending. A missing ledger is not created, because a box whose copy is absent
  must not start a second history of the file.
- An entry whose heading line is already in the ledger is not appended again. The merge handler
  refuses two entries with one opener, and a heading names one agent in one ten-minute bucket, so
  a second run inside it is the same pass. A later pass gets its own row, as by hand.
- The slot goes through `verified-wm-set.sh` (write, read back, retry once) with the four keys
  the by-hand S3c body writes. `priority_inflation` comes from the HIGH count over the active
  count, not the rounded share, so it agrees with the trigger at the 0.70 edge.
- Exit 4 means the report stands but the part named on stderr did not land; each part is tried
  whatever the other did, and the printed text is the by-hand fallback. Exits 2 and 3 record
  nothing, so a blind pass never writes a row, and a `--no-publish` preview records nothing.

## A Mind with a body

Such a Mind (`body_manners.body_present`) has a world of its own with one reader, so `ensure`
answers with one HELD line and exit 0, and reads and writes nothing. The five phases measure what
a fleet shares: which notes went stale under several writers, how the work of a large queue is
spread, and a ledger that the next agent reads. Measured offline on 2026-12-23, in homes built from
the seed:

- **A new home ended in exit 2 every time.** Its tree has no EXPLORE node and its shared queue is
  empty, so three "nonzero" controls failed, and the skill sent the Mind to the 52 KB fallback file
  to do the phases by hand. A new home's first entry checks ask for this scan.
- **A home with goals and notes ended in exit 4**: there is no ledger to append to, and none is
  created.
- **Computing them there anyway was tried and dropped.** In a home with one aspiration, axis 2
  always reads 100% in a single aspiration. That is a MEDIUM signal, and the skill answers a MEDIUM
  signal with a new aspiration.

S1, S3b, S4.5, S4.6 and S5 with its stamp run there as everywhere. A Mind without a body is read as
before.

## Rollout and what is NOT fixed

- A merge handler committed to the registry is dormant on a box until that box's daemon
  restarts (rb-2952), so a both-diverged snapshot on a not-yet-restarted box stays frozen
  until then. One write per window and the in-cycle refresh make that unlikely; they do not
  make it impossible.
- The skill and the script live in the same repository and arrive in one pull, so there is
  no caller/callee skew of the kind guard-4099 describes for a world script calling core.
- `computed_at` is the producer's own wall clock. A fast clock can win with an older reading
  for at most the skew.
- S4.5 and S1 still run on every agent; whether either deserves a snapshot is a separate
  measurement, not assumed here.

## Measurement still owed

The contract is that two COMPUTED snapshots are at least `hours_cadence` apart unless
`--force` was used, the thresholds changed, or a control failed and the agent fell back to the
phase bodies. The test is by grep on the ledger header date after the commit has reached
every box and a full calendar day has passed: count header rows per day, and count how many
carry the COMPUTED block against the one-line REUSED form. The pre-change baseline is the 109
rows in 8 days above. At most six COMPUTED rows a day is what the contract allows.

## Cross-references

- `g-115-10714` — the goal; `g-115-3215` — the S1 cross-agent blindness, left per-agent
- `guard-2585` — scope of the tested artifact versus the produced effect
- `guard-155` — the performing skill is the sole writer of a cadence stamp
- `guard-1871` — staleness from the in-file stamp, never mtime
- `guard-1816`, `guard-907` — when a merge handler is a valid cure; commutativity
- `rb-12853` — a world-scoped census restricted to the shared queue is host-independent
- `rb-2952` — a just-committed merge handler is dormant until the daemon restarts
- tree node `detector-dedup-lease-without-release` — why this is not a claim
- `core/config/conventions/governed-store-write-classes.md` — the recorded decision
- `core/scripts/tests/test_strategic_scan_world.py`,
  `core/scripts/tests/test_coordination_merge_strategic_scan_world_snapshot.py`
