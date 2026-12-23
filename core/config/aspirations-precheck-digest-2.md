# Aspirations-Precheck Digest, part 2 — Phases 0.5g through 0.5k

Second of three parts (part 1, `aspirations-precheck-digest.md`, says why it
is split). Loaded by `bash core/scripts/load-precheck-digest.sh 2`. The
`## Phase` headers, `meter check` calls and drop lines stay in the SKILL.md.

---

## Phase 0.5g


Periodic passive observability check. Every 50 completed goals (configured
in `core/config/aspirations.yaml` → `l1_skew_check.goal_cadence`), compute
per-L1 distribution (structural mass, retrieval volume, mature capability
mass) and post a coordination-board `findings` message on a taxonomy-shape
defect: dominance (one L1 >= 90% of a metric's mass), share_creep (dominant
L1 grew >= 3pp since last fire), or empty_l1. Max/min ratios ride along as
evidence but no longer gate the post (g-115-2455 — a tiny-but-healthy
min-denominator L1 made the ratio unsatisfiable by any taxonomy action).

NOT a user-facing ritual — no email, no pending-question. The board post
gives partner agents and /fresh-eyes-tree (S5) cross-session visibility
into when the L1 boundaries look wrong. Quiet on balanced state.

The cadence gate and the check itself are both inside `l1-skew-check.py`
— a single script, one bash call from this phase. Fail-open: any error
prints to stderr and the loop continues. Exit code 1 on noop is silent.

```
# Budget meter — Magic Wand 2 (g-115-509). Skip when zone==tight.
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check l1-skew-cadence)
# Successor is 0.5g.5, NOT Phase 1 (g-115-3830; successor updated g-115-3222
# when 0.5g.5 was inserted). Both pointers here once read "Phase 1", which skips
# the intervening sweeps entirely. Every successor phase carries its OWN budget
# meter, so handing control to one under a tight budget costs nothing — it gates
# itself and continues onward on its own drop. That is the whole point of the
# immediate-successor rule: every phase must get its own budget decision rather
# than inherit a neighbour's. When inserting a phase here, update these pointers
# to the NEW immediate successor — a stale pointer silently skips it forever,
# which is the orphan class g-115-3222 exists to close.
Bash: core/scripts/l1-skew-check.sh --cadence --post-board
IF exit 0 (fire — cadence crossed, check ran):
    # Script printed its JSON verdict to stdout (LLM context). Board post
    # already fired if any_flagged. Continue silently to Phase 0.5g.5.
    continue
IF exit 1 (noop — cadence not crossed):
    continue
IF exit 2 (stats read error):
    # Stderr already noted. Fail-open. Continue.
    continue
Bash: echo "aspirations-precheck phase documented"
```

Distinct from `/tree stats` (one-shot, depth-only) and `/reflect` Step 7
Tree Health Lint (per-node staleness + cross-refs + width). Those check
NODE health; this checks TAXONOMY shape. The output feeds the /fresh-eyes-tree
ritual (S5) which assembles the briefing when the cadence-300-goal ritual
fires — board posts make the L1 skew visible BEFORE that joint review,
so partners (alpha/bravo) have signal to interpret on their own iterations.
See `core/scripts/l1-skew-check.py` and `core/scripts/tree.py
_compute_by_l1_stats`.


## Phase 0.5g.5


Periodic passive observability check, sibling to 0.5g. Every 100 completed goals
(`core/config/aspirations.yaml` → `scar_tissue_check.goal_cadence`) it measures the
framework's complexity surface and posts a `findings` board message when there is
signal. It is the periodic caller `complexity_budget.py` was written for and never
had: that script's docstring says it exists to give "the scar-tissue review cadence
an objective number to move", but measured 2026-08-01 it had ZERO callers, so the
additive ratchet ran both unopposed and unmeasured (g-115-3222).

Reports two DIFFERENT corpora side by side — they are not interchangeable, and the
originating goal conflated them:

- **half A — FILE surface**: gates, rules, skills, scripts, conventions, plus the
  orchestrator and aspirations.yaml line counts, appended to
  `meta/complexity-ledger.jsonl` so the TREND is visible rather than a spot value.
- **half B — STORE corpus**: guardrail + reasoning-bank active:retired ratio, the
  never-marked-helpful population, and a BOUNDED retirement slate.

**Proposal only, structurally.** The script has no `--apply` path and imports no
mutation helper, so it cannot retire anything even if invoked wrongly. The slate is
input to agent judgment; acting on it stays a deliberate
`bulk-retire-dead-entries.py --apply` run by an agent that has read it. Retirement
is reversible (`update-field <id> status active`), but automating it would replace
one unopposed ratchet with another pointing the other way.

Not in the Phase 0.5e cadence battery, by that registry's own documented scope: the
battery is for cadences "whose fire-action is a single LLM SKILL INVOCATION", and
this one is SELF-ACTING (it posts to the board inside the script) with no
`/scar-tissue-review` skill to invoke. Same exclusion `l1-skew` carries.

Quiet on a clean bill of health: a flat surface with an empty slate posts nothing,
because an instrument that posts on every fire trains its readers to skip it. A
`shrinking` surface is likewise not signal — subtraction is the goal, not an alarm
(`learning-philosophy.md` rule 5).

```
# Budget meter — deferrable cadence sweep (sibling to 0.5e/0.5f/0.5g).
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check scar-tissue-cadence)
# Immediate successor is 0.5g.6, which carries its own meter (see the note in 0.5g).
# Repointed from 0.5h when 0.5g.6 was inserted (g-115-6260) — a drop must skip ONE
# phase, never a span, or it silently disables everything in between.
Bash: core/scripts/scar-tissue-check.sh --cadence --post-board
IF exit 0:
    # Either the cadence had not crossed (noop — silent) or the check ran and
    # printed its report to stdout, having already posted to the board if there
    # was signal. Both are healthy. Continue to Phase 0.5h.
    continue
IF exit 2 (measurement FAILED — could not run):
    # NOT a clean bill of health. An instrument that fails silently manufactures
    # the confidence it should withhold: "no growth reported" would otherwise be
    # indistinguishable from a crash. Stderr carries the cause. Fail-open —
    # continue to Phase 0.5h; the next cadence retries.
    continue
Bash: echo "aspirations-precheck phase documented"
```

Distinct from 0.5g, which checks knowledge-TREE taxonomy shape. This checks the
FRAMEWORK's own carrying cost — the defense portfolio (gates/rules/guardrails) and
the memory stores. See `core/scripts/scar-tissue-check.py`,
`core/scripts/complexity_budget.py`, and `.claude/rules/learning-philosophy.md`
rule 5.


## Phase 0.5g.6


Surfaces goals that are FINISHED but still held at `in-progress` by a worker Body
whose liveness carrier is DEAD. Nothing else closes them: the reducer that would
verify them is gone, and `goal-selector` deliberately refuses to re-execute a goal
claimed by the same mind from another Body. So the work is paid for and unbanked.

**Why this phase exists even though the population is already printed every
iteration.** `stranded-claim-sweep.py` emits the count on every loop entry and it
reads as HEALTH, because its headline is `scanned=346 / kept=346 / released=0` — a
100%-kept sweep looks *cleaner* than a partial one. Measured 2026-08-15 (zeta,
`uname -r` 6.8.0-137-generic): **338 completed-not-closed, up
from 305 the previous day**, with that reassuring line printed the whole time. The
triage script had existed since 14:22 that day with **zero call sites** anywhere
in `core/`, `.claude/`, the cadence registry or `aspirations.yaml` — its only
reference was a suggestion string inside the sweep's own stderr, addressed to a
human who happened to be reading. Producer shipped, consumer absent: `rb-7741`,
reproduced in the very reporter built to fix it. This phase is the consumer half.

```
# Budget meter — deferrable cadence sweep (sibling to 0.5e/0.5f/0.5g/0.5g.5).
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check completed-not-closed-cadence)
# (repointed from 0.5h when 0.5g.7 was inserted, 2026-08-16 — a drop must skip
#  ONE phase, never a span; 0.5g.7 is always-run and must not be skipped here.)
Bash: core/scripts/completed-not-closed-triage.sh --cadence --post-board
IF exit 0:
    # Either the cadence had not crossed (noop — one cheap WM read, no sweep
    # subprocess) or the lane ran, printed the oldest N and posted to the board
    # if a backlog existed. Both are healthy. Continue to Phase 0.5g.7.
    continue
IF exit non-zero:
    # Fail-open — this is an observability instrument, not a gate. Stderr carries
    # the cause; the next cadence retries. Continue to Phase 0.5g.7.
    continue
Bash: echo "aspirations-precheck phase documented"
```

**This lane has no `--apply` and must never be given one.** Both obvious remedies
are measured-rejected, so do not re-derive them. RELEASE converts "held for the
reducer" into "available to anyone", and the scorer then ranks finished work FIRST
on its fresh metadata (`g-115-5177`). BLIND-CLOSE by classifying `outcome_note`
was measured on this exact corpus: a 58% false-positive rate flagging not-done
(the tokens match TOPIC words — a note reading "DONE. … 0 failed" flags on
"failed"), and **22 of 423 notes whose head carries a positive verdict word also
say in that same head that they are NOT finished** (`g-115-6138`: "DIAGNOSIS
COMPLETE, FIX NOT DONE"). Closing those buries open work under a false verdict,
and a wrong predicate applied across 338 goals is unrecoverable at that scale.
The lane therefore reports the note's own first line VERBATIM and computes no
verdict — `guard-2852c` ("LENGTH IS NOT VERDICT") applied to the tooling rather
than only to the reader. Same posture as `scar-tissue-check`, for the same reason.


## Phase 0.5h


Periodic self-health regression check + (Phase-3) tiered revert. Spec:
`core/config/conventions/health-ledger.md` §8–§11. Reads the per-agent health
ledger (`agents/<agent>/health/<date>.jsonl`, appended each iteration by
iteration-close.sh) and evaluates the triple-condition gate (negative composite
trend AND composite below floor AND below_baseline) plus a
consecutive-below-baseline counter (one-off bad iterations do not trip). On a
trip it identifies the most-degraded component signal, attributes the regression
to recent in-window file changes (ranked + constitutional-ring-classified), files
an `Investigate:` goal, and — when revert-eligible — routes the top candidate to
a tiered revert.

**LIVE** — `health_regression.mode: full` (`core/config/aspirations.yaml:1921`) and calibrated, since 2026-07-14 under explicit user authorization. Measured 2026-07-30 (bravo): `health-regression-check.sh --json` returns `mode:"full", calibrated:true`, and a non-trip reports `reason:"interval not elapsed (N/10)"` — never `reason:"mode=collect-only"`.

This header asserted **DORMANT (launch default `collect-only`)** in the present tense until 2026-07-30: the launch default, never re-read after the mode advanced. Nothing failed, so nothing surfaced it — the rb-5818 expired-reason class, and the SECOND occurrence of it in this file. Anchor any check on a LIVE claim rather than a bare `grep -q DORMANT` (guard-1685 referent trap — the token survives its own correction).

The mode gate itself is unchanged and still governs: `collect-only` → `tripped:false reason:"mode=collect-only"`; `detect-and-report` (Phase 2) adds Investigate reports but never reverts; `full` (Phase 3) additionally grants tiered revert.
Rationale (WHY the mode gate): `core/config/rationale/precheck-gates.md`

```
# Budget meter — deferrable cadence sweep (sibling to 0.5e/0.5f/0.5g).
Bash: decision=$(bash core/scripts/aspirations-precheck-budget-meter.sh check health-regression-cadence)

# (Phase 3) Verify any pending reverts from prior iterations FIRST — keep or
# undo+dead-end each whose verification window has elapsed. No-op unless
# mode==full + calibrated + a pending entry exists. Cheap; runs every iteration.
Bash: bash core/scripts/health-revert.sh verify --json   # outcomes logged to context

Bash: verdict=$(bash core/scripts/health-regression-check.sh --json)
Bash: echo "$verdict" | bash core/scripts/health-regression-file.sh
# Files in the agent's maintenance home the one-time calibration-complete goal (edge
# fires once, any mode) and, on a trip, the Investigate goal from the verdict.
# Each is deduped on EXACT origin_signal, never a title substring (g-115-2196).
# Prints {calibration, investigate: filed|exists|...|error, errors}.

IF verdict.tripped != true:
    # collect-only no-op, interval not elapsed, or gate not tripped — all silent.
    continue to Phase 1

# (Phase 3) Tiered revert — only acts when verdict.revert_eligible (mode==full
# AND calibrated). The route command re-checks the gate internally, so passing a
# non-eligible verdict is a safe no-op.
IF verdict.revert_eligible == true:
    # OD-7 courtesy: if the top candidate's file was last committed by ANOTHER
    # agent (git log -1 --format=%an <path>), post a coordination-board courtesy
    # note BEFORE routing, so the partner sees the revert. (Mirror goal deferred.)
    Bash: action=$(bash core/scripts/health-revert.sh route --verdict "$verdict" --json)
    Parse action JSON:
      - decision == "auto-revert": the file was reverted + tracked as pending
        (the verify sweep above will keep/undo it later). Note action.revert.commit.
      - decision in ("agent-unblock","user-unblock"): file the action.unblock spec
        via aspirations-add-goal.sh (participants from action.unblock.participants;
        for user-unblock, also notify the user via the forged notification skill
        per .claude/rules/forged-skill-resolution.md).
      - decision in ("not-eligible","skip-ring0"): no-op.

continue to Phase 1
Bash: echo "aspirations-precheck phase documented"
```

## Folded 0.5i + 0.5j: Curriculum and Evolution cadences, now in the Phase 0.5e Cadence Battery (g-115-2984)

The curriculum-cadence (24h, g-115-1801) and evolution-cadence (g-115-2240)
CHECKS now run in the **Phase 0.5e Skill-Invocation Cadence Battery** above,
alongside the four fresh-eyes/felt-sense cadences — ONE un-skippable call for all
six, checked at the 0.5e position (before 0.5g/0.5h; no ordering dependency —
both are idempotent via their own stamps). Their FIRE dispatch lives in that
battery phase's dispatch loop:
- **curriculum** — guard-33 invariant preserved (NEVER call `curriculum-promote.sh`
  directly): read-only `curriculum-evaluate.sh` → stamp `last_curriculum_eval` →
  route to `/curriculum-gates` ONLY when all gates pass (the SOLE guard-33
  promotion chokepoint; register+defer, non-blocking, deduped). Precheck remains
  a caller of that chokepoint alongside consolidation + evolution.
- **evolution** — precheck-side net so recurring-heavy sessions (which bypass
  Phase 8.8) don't starve evolution; `/aspirations-evolve`'s mandatory final write
  stamps `last_evolution_at_time` + bumps `evolutions_this_session`
  (loop-state-bump-counters --evolution-fired), keeping it idempotent with Phase
  8.8 and respecting `global.max_evolutions_per_session`.

This collapse eliminated the six abbreviate-able per-phase gate calls that let
felt-sense starve 3 days / 581 goals (g-115-2982). The rituals themselves are
unchanged; only the CHECK moved into the battery. Distinct from Phase 8.8
(non-recurring close path evolution check) — the battery is the precheck-side net
that survives recurring-heavy sessions.


## Phase 0.5k

The 0.5k lanes (0.5k.1–0.5k.22 in the SKILL.md tier table) are the deferrable
audit + ratchet sweeps. Each table row is the whole phase: invocation, cost
note, and (where it exists) a parse-shape warning. This section is the
**shared body** for the ratchets' re-fire disposal (g-115-11721); the other
lanes have no prose body and none is created here.

### 0.5k re-fire disposal: owned finding, open unclaimed owner (g-115-11721)

**WHY THIS EXISTS.** Measured 2026-09-30 (omni) and 2026-10-02 (alpha): a 0.5k detector re-firing on a finding whose
owner goal was already open drew a new reading paragraph into the owner's `progress_note` from every agent's
precheck — g-115-10165 took 35 appends / 27,242 chars from five agents in ~2 weeks and was never claimed
(g-115-8734: 16; g-115-5132: 9), and goal-field-append.py rotates a note past 32,768 bytes (g-115-5920, 09-23).
Detection was fast; action did not follow, because NOTHING converted the repeats into work: no goal-selector
criterion counts appends, and the ratchets had no stated disposal for the "REGRESSED and an owner is open" state.

**THE DISPOSAL.** When a 0.5k detector (the ratchets 0.5k.12 / .14 / .20 /
.21 / .22, or any 0.5k lane) reports a finding whose owner goal is **open and
unclaimed**:

1. Re-derive the number yourself (the reading's own value is the re-measure —
   a stale detector number must never be propagated forward).
2. If the re-measure is the same as (or adds nothing new to) what the owner's
   `progress_note` already records: append **ONE short line**, never a
   paragraph: `recheck-mark.sh --goal <owner-goal-id> --lane <lane> --clause
   "<one clause>"` re-checks the owner is open and unclaimed, appends
   `<lane> re-fired [recheck:<agent> <YYYY-MM-DD>]: <clause>` (one line per
   agent per day) and reads the lift back.

3. The `[recheck:<agent> <YYYY-MM-DD>]` marker line is the **selection
   signal**: `recheck_marker.lift_for` (SSOT, `core/scripts/recheck_marker.py`)
   reads the owner's `progress_note` at selection time, and once ≥2 DISTINCT
   agents carry a marker within 7 days while the owner stays unclaimed, the
   goal-selector **owned-redetection floor** hoists a PENDING owner to the top
   selection slot (yielding to the drain-lane and strategic-focus hoists;
   outranked by the reducer-only floor) and emits a stderr banner recorded on
   the verdict sidecar; the claim path is then ordinary. The floor reads
   pending goals only, so a CANDIDATE owner is read by the groomer instead
   (g-115-12442): `groom.py bite` leads with it (`recheck_lift` on the row)
   and its non-HIGH promote passes the intake-pressure cap (`lift_relief`;
   `--necessity` still required, the firing's own cap still binds). Config:
   `owned_redetection` in `core/config/aspirations.yaml` (min_agents=2,
   window_days=7), read by both.

**WHY A MARKER LINE AND NOT A PARAGRAPH.** The line is ~60 bytes, so the note's
rotation cap bounds the pile. The store is append-only under own-cloud
commutative merge (deletion cannot be encoded), so "update one counter line"
means append one SHORT line; the predicate reads the LATEST date per agent,
which makes older lines inert. A paragraph re-measures the same census number
and re-derives the same strays list — the information is the date and the
delta, which the clause carries.

**"SOMETHING NEW" MEANS** one of: the re-measured number moved (census count
changed, a new stray name appeared, a new stalled goal crossed a threshold);
a new cause or bypass door was identified; or the owner goal's claim/status
state changed. When any of those hold, append the line anyway but make the
clause say WHAT is new — the clause is the bounded delta, and a later reader
of the owner must not have to diff two paragraphs to find it.

**WHAT IS NOT COVERED.** A finding with NO open owner goal is a normal filing
decision (file the goal) — this disposal only governs the owned + open +
unclaimed state. A CLAIMED owner is out of scope by construction: the floor's
predicate requires the owner unclaimed, and a claimed goal's precheck appends
continue as today (the claimer reads its own note). Ratchet scripts
stay READ-ONLY reporters: no ratchet writes a marker line itself, because the
re-measure in step 1 is the agent's job (a script re-measure without the
agent's comparison to what the note already records could append a "new"
delta that is not new — the whole point of the one-line clause is the agent's
judgment, bounded to a line).
