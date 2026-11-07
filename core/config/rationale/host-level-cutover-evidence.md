# Rationale: Host-Level Cutover Evidence (refs/hosts/<host>)

Referenced from `core/scripts/store-cutover-check.py` (module docstring, `_fetch_host_refs`,
`_read_host_refs`, `evaluate_bodies`) and `core/scripts/iteration-push.sh`
(`_ip_publish_host_ref`). Traceability: g-115-13807, filed from the g-115-13066 relay. Why a box
that runs current code but no agent is judged on the box's own report instead of a closed Body's
carrier, and what that report cannot see.

## The gap

The per-Body lane reads Body carriers only: `main_base` has one writer, `heartbeat-tick.sh`, once
per Body. g-115-13066 made a host with no live Body count, judged by its NEWEST carrier. An
agentless box (a root cron keeps its checkout current, no agent is bound, starting one there is
human-only) has no carrier of its own, so its newest is a closed Body's, weeks old. That base
leaves the 30-day recency window (`ATTESTATION_MAX_AGE_DAYS`) or predates a seam while the box
runs current code, and the lane reads `dormant_host_unproven`.

Measured 2026-11-06 on a Body box (kernel 6.8.0-142-generic), before this change: the
`deletion_record` store read UNSAFE `dormant_host_unproven` naming one agentless host through a
closed carrier 42,819 minutes old (`seam_not_ancestor`), so `world-delete.sh --apply` refused for
its queued users (g-115-14102, g-115-9601). The `composite` store read SAFE only because the same
host's carrier base was 29.8 days old, 4.8 hours short of the cliff at 2026-11-06T17:39:49Z.

## Why option 1: a report written by what already runs on the box

The goal listed three options. Two were rejected on their own terms.
- A `retired_hosts` row for the box says "decommissioned" about a live host, exempts a live
  daemon's host from every proof, and needs the owner to rule that agentless boxes sit outside
  the lane. The next agentless box would be unproven again.
- Leaving the store UNSAFE until someone starts an agent there is human-only, has no end date and
  repeats for every such box.

The chosen writer is the sync tick (`iteration-push.sh --ff-only`, the g-115-11070 cron). It is
the one process that runs on every such box, it already holds the credentials to reach origin,
and it needs no agent, daemon or loop.

Shapes considered for the report:
- A carrier file through the daemon's own-cloud admin endpoint. That endpoint admits only the
  calling Body's own carrier, the file would need an agent and a sid the box does not have, and
  the tick is plain shell and git.
- Publishing `HEAD`. A box can hold commits origin lacks; another box cannot resolve them, so the
  proof reads `main_base_unreadable`. The merge-base with origin/main is a main commit by
  construction and is exactly what a carrier's `main_base` already means, so one predicate
  (`_prove_commit`) judges both.
- A chain of report commits (parent = the previous report, second parent = the base). It would
  make a backward move a fast-forward and give a real publish time. Not built: it adds a fetch of
  the previous report and two commit shapes to cover a case the log already names (below). Worth
  a goal only if that case is ever measured.

## Why a ref, written from an exit trap

`refs/hosts/<hostname>` has one writer by construction, like `refs/workers/<agent>/<sid>`, and the
name is the carrier's own `host` field (`hostname`), so the lane joins the two on one key. The
publish runs from an EXIT trap in `--ff-only` mode without `--dry-run`, so every outcome of the
tick (fast-forward, nothing to do, a refusal, a merge in progress) reports the checkout as it IS.
It reads refs, sends one ref update and touches no working tree, index or branch. A trap that does
not call `exit` leaves the pre-trap status, so the tick's own exit code survives, and a test pins
that with a tick that exits 1. It is silent when the base is unchanged.

There is no `--force`. The rack repo also refuses to move any ref backwards
(`receive.denynonfastforwards`). Origin forwards every accepted ref update that peels to a commit
to its GitHub mirror and never propagates deletions, so a forced rewind would also leave the
mirror diverged and page its wedge sweep. A refused move is logged by name instead.

## How the lane reads it

`_fetch_host_refs` runs `git fetch --prune origin '+refs/hosts/*:refs/hosts/*'`. The prune is
confined to that namespace by the refspec and is the point: an operator who removes a ref from
origin must withdraw its evidence, and a worker carrier ref is never touched (guard-3660). Refs are
read only when the fetch succeeded. A stale local copy of a withdrawn ref is the one failure that
would read as evidence, so after a failed fetch the lane reads none and falls back to the
carriers, the stricter reading. It runs only for stores that opt into the per-Body lane. The read
uses the remote namespace explicitly, since a default fetch never brings refs outside
`refs/heads` (guard-3213).

Precedence for a host with no live Body: its host ref, else its newest carrier. A host with a
live Body is spoken for by it and its ref is ignored. A host that has a ref and never had a
carrier is judged too: the lane stays a floor, and the floor now includes every box that reports.
That direction only adds obligations a reporting box can meet by pulling and ticking.

A ref carries no publish time, so its `ts` is the committer date of the base, a lower bound on
when the host last reported. Retirement therefore needs NOTHING the host published (carrier or
ref) to be newer than `retired_at`, and a ref whose base date cannot be read never exempts. The
report adds `dormant_proven_hosts` (each proven host with the evidence that carried it),
`dormant_by_host_ref`, `host_refs_read`, `host_refs_seen` and `host_refs_fetch_ok`, and every
dormant row carries `evidence`: `host_ref` or `body_carrier`.

## What it cannot see

- A tick that stopped. The ref keeps its last base and is judged by that base's commit date on
  the same 30-day horizon, so a dead tick reads proven until the horizon, as a dormant carrier does.
- A checkout reset or rolled back below its own last report that the tick cannot heal (a dirty
  tree). The rack refuses to lower the ref, so the lane keeps reading the newer value. The tick
  logs `NOT lowered ... BEHIND its own last report`; the first run of the lane after such a reset
  is the moment to read the log.
- A daemon older than its checkout. `main_base` is the checkout, for carriers and refs alike.
- A box that cannot write to origin (a read-only deploy key, the known guard-1021 shape). The
  tick logs `push of refs/hosts/<host> FAILED` and the host is judged by its carrier, or unseen.
- Two boxes answering to one hostname. They race for one ref and the second may be refused.
- A box that runs no tick (laptops, WSL hosts) reports nothing and stays outside the floor.

## Rollout, and what a later reader must check

1. The reducer merges the worker ref that carries this change (g-306-284).
2. Each box's cron tick fast-forwards onto it (every 20 minutes).
3. The next tick on that box publishes its ref.

Read it back from origin, not from a local ref: `git ls-remote origin 'refs/hosts/*'`. Then
`bash core/scripts/store-cutover-check.sh --store deletion_record` reads SAFE while the agentless
host stays agentless, and its `per_body.dormant_proven_hosts` row names that host with
`evidence: host_ref`. A SAFE whose row says `body_carrier` was carried by the old evidence.

## Tests

`core/scripts/tests/test_iteration_push_host_ref_g13807.py` (the writer, against hermetic origin
and clone pairs) and `core/scripts/tests/test_store_cutover_host_refs_g13807.py` (the decision
core, the `cmd_check` wiring, and writer to reader over real git, with the predicate refusing a
seam the base does not contain as the control on the same path). Every behaviour above has a
two-way mutation proof recorded with the goal.

## Cross-references

- guard-3213 (namespace-agnostic remote read), guard-3660 (never retire a worker ref from a
  read-only lane), guard-1021 (read-only deploy keys), guard-2469 (a control shares the write and
  read path), rb-12671 (ref forwarders wedge on non-commit refs: a report points at a commit)
- `core/config/rationale/store-cutover-attestation-predicate.md` (the predicate both evidences use)
- `core/config/rationale/aspirations-store-segmentation.md` (the lane's design and what it never saw)
- the world convention `fleet-monitoring-coverage.md` (agentless boxes: report, do not fix)
