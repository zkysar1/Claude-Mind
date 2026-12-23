# Rationale: Pending Phase-6 Spark Sentinel Consumer

Referenced from `.claude/skills/aspirations/SKILL.md` Phase -0.5c.2. Why the consumer reads a persisted sentinel instead of the close's stdout, why each clear is read back, and why a deep sentinel is never cleared on its TTL alone.

## Why the sentinel outlives a backgrounded close

When recurring-close.sh's wall-clock
exceeds the Bash 2-minute timeout the call backgrounds, the harness fires
the stop hook before bg completes, and the LLM re-enters /aspirations loop
never seeing the stdout outcome-aware imperative — Phase 6 spark was
silently bypassed on deep recurring closes (observed 2/2: g-115-760
bfzr7dvyk + g-115-754 bo42a8rld). This consumer decouples Phase 6
dispatch from bg-completion: the sentinel persists on disk, visible to
next-iteration entry regardless of when recurring-close.sh's stdout
arrives.

## Why each clear is read back

The clear routes through verified-wm-set.sh, not a bare wm-set.sh
(g-115-3698). THIS slot is the specimen the defect was measured on: a clear
that did not land left the sentinel SET, and because the write was
fire-and-forget nothing noticed — the next iteration re-entered this consumer
against already-handled state. It was distinguishable from a producer re-arm
only because `set_at` was UNCHANGED, which is a forensic accident, not a
signal anyone can rely on. verified-wm-set.sh writes, reads the slot back,
asserts equality, retries once, and fails loud. rc alone is not sufficient;
the read-back is the assertion. All four clears below share this rationale —
it is stated once, here.

## Why a deep sentinel is never cleared on its TTL alone (g-115-13639)

The sentinel carries `set_at` and `expires_at = set_at + 60 min`. recurring-close.sh writes it when the close STARTS (deliberate: an aborted close costs one redundant spark, a lost one is silent; guard-2932, guard-6607), so the 60 minutes must cover the whole close plus every LLM gap, not the time since the work finished.

The branch that cleared an expired sentinel used to run before the dedup check. One close on record outran the TTL: g-001-08 on foxtrot, 2026-09-22, as reported in g-115-9998's progress note and not re-measured here. set_at 03:17:58, expires_at 04:17:58, the close ran about 62 min, and the consumer read the sentinel at 04:20:15. The check printed `fire`, which was correct because `spark_fired_session` held no record of that goal; the literal protocol would have cleared the sentinel without calling the check and dropped Phase 6 on a deep outcome. foxtrot fired the spark by hand.

Expiry says the RECORD aged out. It says nothing about whether the obligation was discharged (guard-2620: a clock event is not a measurement). The firing record (`spark_fired_session`, else the execution diary's replay row) says whether it was. So for a deep sentinel the check runs first, expired or not, and a clock never decides.

Two shapes of a slow close, and why `--consumed-at` exists.

1. The spark did not fire in-turn. No record exists, the check prints `fire`, and the owed spark runs.
2. The spark fired in-turn when the close ENDED, which is the order recurring-close.sh's terminal imperative prescribes. The record is stamped after `set_at + 60 min`, outside the window's upper bound `[set_at + DEFAULT_WINDOW_MIN]`. Without the flag the check prints `fire` and the spark runs twice. The old TTL-first order cleared this shape by accident, so reordering alone would have traded one silent loss for one redundant spark.

`--consumed-at` lifts the upper bound to the moment of consumption when that is later than `set_at + 60 min`. It never lowers the bound and is ignored when absent, unparseable or tz-aware, so `test_the_occurrence_floor_keeps_the_upper_bound` still pins the legacy bound for a caller that does not pass it. The lower bound is untouched: the occurrence floor (`occurrence_started_at`, g-115-9998) still keeps an earlier occurrence's stamp from counting.

Alternatives weighed and not taken.

- Lengthen the TTL. g-115-9998's evidence on the lookback constant is that widening a wall-clock bound only moves the cliff.
- Expire from the close's completion. That needs a second sentinel write at the end of two producers (recurring-close.sh, iteration-close.sh) and does nothing for a sentinel left behind by a killed close.
- Consult the dedup check first (taken). No producer change, and the record, not the clock, is the discriminator.

Not changed here, and why. NOT MEASURED: how often either of these happens.

- A deep sentinel with no record fires at any age. An old sentinel whose spark was never recorded and left no diary row fires a late spark. That is the module's own asymmetry (a redundant fire is wasteful, a suppressed one loses learning), and the sentinel carries goal_id, source and summary, so the handler does not need the live context.
- `write_phase6_sentinel` in recurring-close.sh still reads an expired payload of ANOTHER goal as dead and overwrites it (the guard-2104 REFUSE-GUARD reads `expires_at` alone). A held deep sentinel that aged out before it was consumed can still be cancelled there. Relayed to the reducer, not changed.

## Why the entry battery decides the row (LLM-reduction item 384)

Every input the decision needs was already in the battery's reach: it reads the sentinel from the WM file (the payload on its line IS the read), `spark_fired_session` sits in the same file, and the diary is the bound agent's `session/execution-diary.jsonl`. So the battery calls `spark-fire-dedup.py`'s `decide()`, the same verdict `check` prints, with its own clock as `--consumed-at`, and puts `decision` and `why` in the payload. The order above is kept: a deep sentinel is decided before any TTL test. The dispatch text is the protocol, and the model still invokes the spark and runs the one clear (the battery stays read-only). A battery error is `decision: unknown`, never `skip`; the model then reads `core/config/orchestrator-branches/pending-spark-by-hand.md`, the old pseudocode word for word.

## Cross-references

- guard-2620 — an expired block signal is not a resolved one; expiry is a clock event, never a measurement
- guard-2936 — never decide Phase 6 dedup with the bare check; pass the sentinel's set_at and producer
- guard-1870 — a one-shot sentinel's clear never shares a call with the write it gates
- rb-1570, rb-2615, rb-4913 — the earlier false-fire and window-bound lessons this window grew from
- `core/scripts/spark-fire-dedup.py` — the check; `--consumed-at` is g-115-13639
- `core/scripts/tests/test_pending_phase_6_spark_sentinel.py` — the pins, including the consumer-order pin
- `owed-close-sentinel.md` — the sibling slot whose lifetime must differ from this one's
- `.claude/skills/aspirations/SKILL.md` Phase -0.5c.2 — the consumer
