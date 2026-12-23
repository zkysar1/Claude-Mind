# Rationale: History Snapshot Deferral — why the pre-image snapshot is written after the lock

Referenced from `core/scripts/_fileops.py` (section "Deferred history snapshots") and `core/config/conventions/history.md` (section "Deferred snapshots under the fleet lock"). This file holds the design reasoning for moving the whole-store history snapshot out of the fleet-wide critical section (g-115-15190); the convention file holds the operating facts.

## Why the snapshot left the lock

A daemon write to a shared store runs under two locks, a thread lock and the fleet-wide store lock. Inside them it refreshes the store of record, takes the history snapshot, writes the new bytes, pushes them to the remote store and stamps the sync state. Every peer that wants the same store queues on the fleet lock for that whole span. The hold sampler (`mind_api/state/write-hold-samples.jsonl`) attributed 11% of its samples on one box and 24% on another to the history snapshot (read before g-115-14262, see the last section), so the snapshot was a measured share of the hold, not the largest one. Moving it is the first of four fixes the hold breakdown ordered; the remote head-key write, the local mirror write and the changelog lock keep their shares and this change does not touch them.

The snapshot is not part of what the lock protects. Its input is the file as it stands after the refresh and before the write replaces it. Once those bytes are in memory nothing the lock guards can change them, so reading them under the lock and writing them after it yields the same snapshot, later.

## Why none is skipped, merged or sampled

A box's snapshots of a shared store are a recovery layer for every writer's rows, because each daemon write refreshes from the store of record before it snapshots (guard-7467@ayoai-mind). The recovery point after a peer's clobber is this box's last own snapshot before it, so every snapshot skipped or merged widens the gap in which a peer's rows cannot be recovered. The deferral therefore changes WHEN a snapshot is written and never WHETHER: each snapshot taken inside a block is queued in the order it was read, and each is written.

The read stays where the inline write began, after the refresh (rb-7879@ayoai-mind), so the bytes are what the inline path would have written.

## Why the bytes and the stamp are taken under the lock

A snapshot has to hold what the write REPLACED. Read after the lock is released, the file may already hold a peer's write, and the snapshot would store the peer's content under this write's name. So the bytes are read inside the lock. The manifest name carries a timestamp, and stamping it when the snapshot is written would sort a late snapshot after writes that came later, so the stamp is taken at the read as well and handed to the store (`_history_store.save(..., timestamp=)`). Names sort in capture order however late a snapshot lands.

## Why one ordered thread

A delta snapshot is taken against its file's newest manifest, so two saves of one file must not overlap and must run in the order they were read. One first-in first-out thread gives both without a table of per-file locks, and it caps the disk and CPU the snapshots take beside request threads at one save at a time. The thread exits when the queue is empty and the next submit starts a new one, so an idle process holds none.

## Why a switch and not a default

A deferred snapshot is a trade: the lock is held for less, and the write-ahead guarantee is given up (next section). The trade pays in proportion to the snapshot work left inside the lock. When this was written that work was 0.41 s for a delta and 1.4 to 1.5 s for an anchor on a 43 MB store, and the hold sampler put the snapshot in 11% and 24% of the samples inside a long hold. The saved-version cache and level-1 gzip of g-115-14262 then cut it to 0.08 s and 0.5 s on the same store, so what is left to move is about 0.1 s per write averaged over a 20-write chain on this box, under 1% of a hold whose work is about 17 s; the fleet's own share after the cache is unmeasured. Weakening a recovery layer for that gain is a choice for whoever reads the sampler after the cache has propagated, so the deferral ships off: `FILEOPS_HISTORY_DEFER=1` turns it on, on any backend, and unset or `0` is the inline write-ahead snapshot. Only the daemon's `file_locks.locked` opens a block today; every other caller of `save_history` writes inline whatever the switch says.

Read again 2026-12-22 (g-353-13677): two boxes still had the snapshot at 40% to 57% of the samples inside long holds, from work the cache never touched: a sorted listing of every manifest (the goal store) and difflib on the 4 MB tree index, 12 to 44 s per write. `_history_store` now does both in linear time (the same index writes: 0.05 to 0.16 s), so the switch stayed off and the write-ahead guarantee stays. Judge the switch only from samples taken after that change.

What would change this: a box that runs the cache code and whose sampler still puts the history snapshot above 5% of the samples inside a hold. Set the switch in that daemon's environment, restart it, and read the same sampler again.

## What the move gives up

Inline, the order was snapshot, then write: a crash at any point left the pre-image in `.history/`. Deferred, the new bytes are written and pushed first and the snapshot lands seconds later. A process killed without unwinding the interpreter (SIGKILL, power loss) inside that window leaves a write whose pre-image is not in `.history/`. A normal interpreter exit drains the queue first (`atexit`, 25 s bound).

The previous version of the remote head key also holds the pre-image while the remote store keeps noncurrent versions, but an agent box cannot read that retention rule, so it is not counted as cover (archive-before-delete: an unreadable recovery layer is absent). The exposure is a hard kill inside a window of seconds; whether the gain pays for it is the question of the previous section.

## Why a full queue writes on the caller, after the lock

Each queued job holds a whole store's bytes, so the queue is bounded (32 snapshots, 256 MiB). Past the bound the options were to block the lock holder, to drop a snapshot, or to write on the dispatching request. Blocking puts the wait back inside the lock, the cost this change removes. Dropping breaks the rule above. So the request waits for its own file's queued snapshots (60 s at most) and writes its snapshot itself once the lock is free: a backlog slows that one request and nobody queued behind the lock. A snapshot written inline outside any block does the same wait first, so order holds across both paths. Past the 60 s bound the snapshot is still written, possibly ahead of an older one; names still sort by capture time.

A failed deferred write never reaches the writer's caller: the write it follows already succeeded, and a snapshot failure was always best effort. It is recorded in `meta/history-save-telemetry.jsonl` with `ok: false` and printed to stderr.

## Measured effect, and what is not

One box, a copy of the 43.3 MB goal store, 24 writes through the real `file_locks.locked` and `history.snapshot` with a local lock (remote write and refresh not included), switch off against on, interleaved. Before g-115-14262 reached this tree the lock hold read 0.92 s median inline against 0.30 s deferred. With the saved-version cache and gzip level 1 merged it reads 0.29 to 0.37 s inline against 0.24 to 0.31 s deferred over four back-to-back runs each, 0.29 s against 0.22 s paced 1.5 s apart, and the slowest hold falls from 0.66 to 0.83 s to 0.29 to 0.49 s because an anchor's gzip leaves the lock. Raw `_history_store.save` cost fell with the cache: 0.28 to 0.76 s to 0.06 to 0.12 s for a delta, and 1.4 to 1.5 s to 0.46 to 0.58 s for an anchor. The box ran at a load of 14 to 37 on 20 cores. The fleet hold on the own-cloud backend is NOT measured: it needs the change deployed with the switch on and the daemon restarted. The evidence set is under `world/audit-reports/g-115-15190/`.

## Cross-references

- g-115-14262 — the saved-version cache and level-1 gzip in `_history_store.save` that cut the inline snapshot cost before this was measured (why the deferral ships off)
- guard-7467@ayoai-mind — the snapshot as a recovery layer for every writer's rows (why none is dropped)
- rb-7879@ayoai-mind — the snapshot is taken after the backend refresh (why the read stays where it was)
- `core/config/conventions/history.md` — operating facts: switch, flush, telemetry fields
- `core/scripts/tests/test_history_snapshot_deferral_g115_15190.py` and `mind_api/tests/test_file_locks_history_deferral_g115_15190.py` — the tests, including the completion-order assertions behind the ordering claims above
