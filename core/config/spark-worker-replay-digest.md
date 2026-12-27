# Worker Spark Replay: Non-Empty Slot Digest

Referenced from `.claude/skills/aspirations-spark/SKILL.md` → Phase 6.5 →
"Worker Spark Replay (g-306-176)". Loaded on demand — never in the hot path.
It runs only when `spark-capture-batch.sh open` prints `batch:`, which needs a
worker Body to have captured observations; on an empty slot (the common case on
a single-Body agent) that script writes the provenance record and the skill
carries on.

Moved word for word from the skill on 2026-12-18 (LLM-reduction item 97), so
every spark run with an empty slot reads about 7 KB less. "Below" in the text
means the Phase 6.5 handlers in the skill itself (reasoning bank, guardrails,
operational gotcha, forge awareness, pattern outcome); the sq-013 handler is
in `core/config/spark-handlers/sq-013.md`.

```
ELSE (`open` printed `batch:` and wrote the batch file):
    # BOUNDED BATCH, k GOALS per pass, never the whole slot (g-115-10001). The
    # script took the k OLDEST goals by `_item_ts` (25 at zone fresh | 10 normal |
    # 3 tight; an unknown zone is tight), keyed by gid(entry) = entry.goal_id or
    # entry.goal, the drain's own matcher (g-115-10348); residue is never batched.
    # It wrote "worker-spark-replay: FIRED, N observation(s) from <goal ids>" to
    # the diary BEFORE any drain (g-306-251). Output its `batch:` line.
    # Rationale: core/config/rationale/worker-spark-replay-bounded-drain.md
    FOR EACH entry in the batch file's `entries`:
        Run the SAME handlers below (reasoning bank, guardrails, operational
        gotcha, forge awareness, pattern outcome) over entry.observation,
        using gid(entry) / entry.category in place of the current goal's —
        the artifact must be attributed to the goal that PRODUCED the
        observation, not to whatever the reducer happens to be closing. Cite
        entry.sq_trigger when present. The PLACEMENT CHECK below applies to
        these too (domain observations -> domain-scoped entries).
        DEDUP BY PROVENANCE FIRST (guard-7379): if an entry sourced from
        gid(entry) already states the lesson, do not strengthen or re-add.
        Batch it: `py -3 core/scripts/lesson-dedup-probe.py --lessons-file <f>`.
        # WORK-DISCOVERY RELAYS FILE GOALS HERE.
        # Rationale (WHY relays file goals + WHY the dedup spans terminal
        # statuses): core/config/rationale/sq013-work-discovery-relay.md
        IF entry.sq_trigger == "sq-013"
           OR entry.observation names actionable work needing an owner
              (a defect to fix, a follow-up, a capability gap, a dependency):
            Run the sq-013 work_discovery handler (Read
            core/config/spark-handlers/sq-013.md) over entry.observation with `discovered_by = gid(entry)`
            (`work-discovery-file.sh --from-goal`, never a JSON field)
            and the SOURCE goal's aspiration as the default target ONLY when the
            work serves that aspiration's declared outcome; a framework-mechanism
            defect found while building a product outcome does not, so take
            handler step 2b and file it under the aspiration that owns the
            mechanism, never into a proving lane whose score lift it would then
            ride (g-378-18444) — NOT the goal the reducer is closing. Dedup
            FIRST on BOTH axes. PHRASING
            (guard-1204, guard-2228): `--title-contains` on one stem cannot
            find a differently-worded owner — try two distinct token sets, and
            check the source goal's outcome_note for an id it filed OR a fix it
            SHIPPED (g-306-360), guard-3738. STATUS (guard-5176, guard-4938):
            feed EVERY status, candidate included.
            Run ONCE per batch (one corpus read):
              bash core/scripts/aspirations-query.sh --full --goal-status \
                   "$(py -3 core/scripts/sq013-dedup-probe.py --corpus-statuses)" \
                | py -3 core/scripts/sq013-dedup-probe.py --positive-control \
                     --subjects-file <batch file> --session-start <ISO> \
                     --census-file <(bash core/scripts/aspirations-read.sh \
                     --source world --active-compact)
            BATCH rc (never 3): 2 = broke, NEVER file; 4 = a MUST-READ row; 0 =
            no MUST-READ row, NOT no owner. Each ROW's verdict decides: open
            the id a MUST-READ/DECLINE row names, test it (guard-5147). FILE =
            no LIVE owner only (guard-5278): re-run an AGED relay at HEAD
            (guard-7398), then file with the sq-013 origin_signal mapping and put
            "relayed by <agent> worker Body (spark_capture from <gid(entry)>),
            filed at reducer spark replay" in the description so the provenance
            is on the record. FILING TOOL (gap-021): 2+ goals into one
            aspiration go through `aspirations-file-goalset.sh <plan.json>
            --dry-run` (resumable, per-goal override_duplication), not a
            hand-built loop (11-03, 11-09, 11-17).
            Do NOT skip this because the observation also
            produced an rb entry — a lesson and a work item are different
            artifacts (worker-loop 3.5 vs 3.66).
    # BOUNDED SUBTRACT, not a blanket clear, and only AFTER the handlers ran: a
    # crash before it re-replays the batch next close (the semantic-overlap gates
    # dedup it), while subtracting first would lose it. wm-drain-goals.sh
    # re-asserts the predicate inside the write lock (guard-3881).
    Bash: bash core/scripts/spark-capture-batch.sh drain --batch <batch file>
    rc 3 = `removed` > batched: rows that reached the slot after `open` were
    drained unread; log the count it prints. `kept` > 0 is EXPECTED (the next
    close's remainder). The terminating condition is a RE-READ that comes back
    empty, NEVER exhaustion of the opening enumeration (guard-5718). Never
    re-write the remainder yourself: `wm-set` does not stamp `_item_ts` (guard-6289).
```

Do NOT skip the drain. The slot is in `RESET_SURVIVING_SLOTS` — it deliberately
outlives the consolidate Step-5 `wm-reset` that would otherwise wipe it between
its Step -1 delivery and this consumer — so this block is the ONLY thing that
drains it, and a skipped drain re-replays the same batch every close.

⚠ **Do NOT restore the blanket `wm-clear.sh` here** — above all not when the slot
looks too big to drain, the exact condition it is wrong for. Measured
(g-115-10001): a verified archive-then-clear of 3,187 entries was **undone inside the
hour** by `merge_wm`'s union from a Body's stale baseline. **The 50-item cap is NOT
inert** — claimed inert here until 2026-09-22, when `wm-prune.sh` cut 3,060
to 50 in one call, all `load_bearing` (merge restored 2,631).
The restore signal is the drained goal_ids REAPPEARING —
NOT a non-decreasing `kept`, which arrivals produce (guard-2997). **Residue**: entries with
neither `goal_id` nor `goal` cannot appear in the drain's goal-id set and are excluded from the
batch deliberately, so progress stays monotonic and the residue stays countable.

Rationale (WHY not a clear, both measurements in full, the second-box reading):
`core/config/rationale/worker-spark-replay-bounded-drain.md`

## Why the replay exists

Moved word for word from the skill's Worker Spark Replay block on 2026-12-24
(LLM-reduction item 486). "This phase" is the skill's Phase 6.5 and "this block"
is its Worker Spark Replay block; "the handlers below" are the Phase 6.5 handlers.

A WORKER Body skips every reducer-only phase, so this phase never executes on
the worker path and six learning lanes are structurally unreachable there
(rb-creation, guardrail-extraction, gotcha-detection, forge-skill,
pattern-outcome, experience-file-loading). Workers therefore APPEND their
observations to the `spark_capture` WM slot during their Phase 3.5, and
`body-merge.merge_wm` carries the slot into the reducer's WM at
generalize-down. This block is where that captured learning finally reaches the
handlers below.
