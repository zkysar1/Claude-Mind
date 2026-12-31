# Rationale: aspirations-execute

Referenced from `.claude/skills/aspirations-execute/SKILL.md`. WHY reasoning for
eight structural choices across Phases 4.04, 4.05, 4.25, 4.5, and 4.7,
and intelligent-retrieval Steps 4a and 5b.

## Why decision-rule counters must be encoded (Phase 4.04)

Tree nodes carry `## Decision Rules` lines (`- IF X THEN Y — source: ...`)
that the retrieval lane surfaces alongside the node body. When execution
actually relied on one of those rules, that fact must be encoded — otherwise
`reflect-maintain` Step 1d cannot distinguish dead rules from fresh ones, and
the active-forgetting pass leaves stale rules in place. Counter format:
`— applied: N (YYYY-MM-DD)` suffix appended to the rule line on first use,
incremented on subsequent uses. The increment is idempotent within a call
but NOT across calls (every cited use bumps the counter once).

## Why drift-check fires for long executions (Phase 4.05 — Mid-Execution Drift)

Phase 4's retrieval snapshot is taken before goal invocation. For goals that
take 30+ minutes wall-clock OR produce result text exceeding 4000 chars, the
world may have changed during execution — partner agents may have completed
related goals, new board posts may have arrived, the agent's own writes may
have invalidated retrieved nodes. Without a drift check, Phase 4.1's
guardrail consultation and Phase 4.2's domain steps run on stale context.

Per `.claude/rules/retrieve-before-deciding.md`: every consequential decision
should retrieve in the same turn. A long execution effectively spans multiple
decision points; the snapshot ages out.

## Why long results are chunked instead of bundled (Phase 4.05 Chunked-Encoding Producer)

When this branch fires (long execution), the result.text often contains
multiple distinct learnings — different files modified, different probes
run, different conclusions reached. Bundling all of those into ONE Phase 8
encoding payload collapses them into a single Key Insight paragraph; each
finding scores against the gate as a single average rather than on its
own merit.

The shared chunk schema (Section F of
`core/config/encoding-protocol-digest.md`) lets Phase 8 process N distinct
encoding decisions instead of one bundle. Producer here, consumer in
Phase 8.

## Why probe-outcome drift uses HIGH priority and dual-write (Phase 4.5 Probe-Outcome Surprise)

Probe drift is the specific failure mode behind multi-hour false-blocker
incidents (rb-334 14-hour stall, rb-389 silent ssh failure, rb-246
synthetic probe). Two surfaces ensure either Phase 8 (sensory_buffer →
encoding gate → tree update via high_surprise priority) OR
consolidation's Step 2.25 (knowledge_debt sweep) catches it; one of the
two will fire on any session-end path.

See `core/config/conventions/encoding-triggers.md` E7 row for the full trigger catalog entry.

## Why Phase 4.7 (Full-Suite Recommender) is advisory, not blocking

Origin: g-115-744 / g-115-746 incident — a deep code closure narrated
"All tests pass" based on the targeted new test only, missing a
`testSymmetry` regression that the full Java suite would have caught.
g-115-858 is the Idea that surfaced the gap; this phase is its Apply.

Posture: ADVISORY, fail-open, always exits 0. The gate's value is the
visible stdout banner; the LLM is expected to act on it (run the
recommended commands) BEFORE narrating "all tests pass" in Phase 5.
Mirrors the pre-apply consult gate (Phase 4) — visibility beats hard-block,
because (a) suite runs are 30s–5min wall-clock and should be a deliberate
LLM decision, and (b) some deep closures are documentation-only where the
suite adds no signal.

## Why a worker Body may write the experience record of its own goal (Phase 4.25)

Moved word for word from the Phase 4.25 block of
`core/config/execute-protocol-digest.md` (LLM-reduction item 372), which keeps
a pointer here and the operating rules: the record only for a goal this Body
holds, rc 3 otherwise; hypothesis resolution reducer-only; `no_claim` means
the add relayed it, never retry.

```text
── WORKER BODY: THIS STEP IS YOURS FOR YOUR OWN GOAL (g-306-418) ──────
Until 2026-09-03 experience-add.sh refused EVERY worker write and exited 0
while doing it, which contradicted this very step: worker-loop Phase 3
grants a worker "Phase 3.9 .. 4.5", and 4.25 lives inside that range. The
contradiction was documented (g-115-5058) and proposed to be resolved by
narrowing the DOCS to match the refusal. The owner chose the other
direction, and the reasoning is the part worth carrying:

  an experience record is the raw TRACE of one goal's execution — the
  INPUT to reflection, not a learned artifact — and the store is
  append-only with locked appends. N workers each appending the trace of
  the goal THEY executed do not become N encoders. One archive, N honest
  authors. Reflection over the merged result stays the reducer's.

THE PARTITION, and it is the same sentence worker-loop/SKILL.md Phase 3.6
points here for — one statement, two readers:
  ALLOWED from a worker : the experience record for a goal THIS Body HOLDS
                          (claimed_by_sid == MIND_SID) — SUBJECT to the
                          runner-claim precondition below.
  REFUSED from a worker : agent-wide or unscoped experience writes, and
                          every tree / reasoning-bank / guardrail / journal
                          write. Those stay reducer-only — the convergence
                          invariant is narrowed here, never repealed.

TWO THINGS THIS PARTITION DOES NOT GRANT — both measured 2026-09-03 on the
unit that shipped it, and both easy to misread from the ALLOWED line alone:

1. HYPOTHESIS RESOLUTION IS NOT INCLUDED. An earlier draft of this block
   said a worker may also resolve the pipeline hypothesis attached to its
   goal. It may not, and the capability was never built: pipeline_write.py
   ::move sets rec["stage"] = target_stage UNCONDITIONALLY, with no
   already-terminal check anywhere below it, so "resolve without
   duplication" is not a property that exists to be granted. Granting the
   permission without the guard would turn a refusal into a silent
   double-resolve. Tracked by g-306-421 (precondition) and g-306-417
   (feature). Until both land, hypothesis resolution stays reducer-only.

2. PASSING THIS GATE IS NOT THE SAME AS THE WRITE LANDING. experience-add
   is an AGENT-WIDE store write, so it sits behind a SECOND, independent
   fence: the box must hold the agent's runner claim. A worker Body on the
   reducer's own box holds it and the write lands. A CROSS-BOX worker does
   not, and the store returns {"error":"no_claim"} — structural, not a
   race, so do not retry or refresh. Measured: alpha worker on box A with
   the claim live on box B. The correct response is to stop: the add relays the
   record to the claim holder, which registers it (conventions/experience.md,
   "Registering a Relayed Record", g-399-08).
   Note what this means for testing: a hermetic test that stubs the store
   CANNOT see fence 2, so a green suite over this gate says nothing about
   whether a cross-box worker's record actually lands (rb-9476 shape — a
   scoped fix can be correct at its own layer and inert one layer down).

THE GATE IS IN THE SCRIPT, so you do not have to self-police it: it
resolves the record's goal (goal_id field, else derived from an
exp-{goal-id}-{slug} id — g-115-1917), reads the LIVE claim, and exits 3
unless this Body holds it. rc 3, never 0: a refusal you cannot detect is
the g-306-252 / guard-5596 defect class. An UNREADABLE claim also refuses —
a claim that cannot be read is not one that may be assumed
(core/config/conventions/reducer-promotion.md's "refuse on unverifiability").

A worker still writes its Phase 3.6 exp_capture WM entry as well. The two
are not redundant: this record is the archived trace, that lane carries the
verbatim_anchors and the outcome_class the reducer needs at generalize-down,
and it is the only one of the two that survives if this box never syncs.
```

## Why the Step 4a commons hook has no Bash: line in the digest (Step 4a)

Moved word for word from Step 4a of `core/config/execute-protocol-digest.md`
(LLM-reduction item 461), which keeps one line ("Do not add a Bash: line here;
retrieve.sh fires the hook (g-335-667)."), a pointer here, and the live line
about the convention being SSOT for the arguments. The test that
pins the behaviour reads `retrieve.sh`, not the digest:
`core/scripts/tests/test_retrieve_commons_hook.py`.

```text
# THERE IS NO INVOCATION LINE HERE ANY MORE, AND ITS ABSENCE IS THE POINT (g-335-667).
# The call now lives INSIDE core/scripts/retrieve.sh, fired by the Step 4 command above.
# History: the slot shipped 2026-07-26 with this step reading only "Follow each Step in
# the convention" — prose, real command one indirection away. g-335-666 replaced that
# with a literal Bash: line here, and the fire rate stayed PARTIAL: a box logged 2
# invocations while another box logged 0 across three Phase-4 executions. Prose and a
# Bash: line in a digest are the SAME enforcement class — changing the FORM of an
# instruction does not change WHO executes it. Do NOT "helpfully" restore a Bash: line
# here; that is the exact regression, and it would double-fire the producer.
# The convention remains SSOT for the ARGUMENTS and verdict semantics.
# The ordering constraint above is now structural rather than documented: the merge
# happens inside the same script invocation that rewrites retrieval-session.json, so it
# can no longer be clobbered by it.
```

## Why --infer counters stay zero for goals that skip retrieval (Step 5b)

Moved word for word from Step 5b of `core/config/execute-protocol-digest.md`
(LLM-reduction item 461), which keeps a one-line summary and a pointer here.
The line number cited is as it stood when the note was written.

```text
# SCOPE LIMITATION (g-001-122 / bravo iter 52): utilization-feedback `--infer` and
# `times_inferred_helpful` counters are only populated when this Step 4 executes.
# Goals that skip intelligent retrieval (routine recurring goals: email check,
# operator health, hippocampal replay) do NOT produce retrieval-session.json,
# so iteration-close.sh learning-gate silently passes (line 288: `[[ -f "$ret_file" ]]`).
# Effect: `times_inferred_helpful=0` across all stores is expected for sessions
# dominated by recurring goals. --infer is a signal for retrieval-using goals only.
# Not a bug — a scope boundary. See g-001-122 reasoning for future widening option.
```

## Cross-references

- `reflect-maintain` Step 1d — active-forgetting pass that reads decision-rule counters (Phase 4.04)
- `.claude/rules/retrieve-before-deciding.md` — consequential-decision retrieval rule (Phase 4.05)
- `core/config/encoding-protocol-digest.md` Section F — chunk schema produced here, consumed by Phase 8 (Phase 4.05)
- rb-334, rb-389, rb-246 — probe-drift false-blocker incidents (Phase 4.5)
- `core/config/conventions/encoding-triggers.md` E7 — probe-outcome-divergence trigger catalog entry (Phase 4.5)
- g-115-744, g-115-746, g-115-858 — testSymmetry regression incident and Idea origin (Phase 4.7)
- `.claude/rules/run-full-suite-after-deep-code.md` — full-suite command reference (Phase 4.7)
- g-306-418, g-306-421, g-306-417 — the worker experience-write partition and its two exclusions (Phase 4.25)
- g-335-666, g-335-667 — the commons hook moved from a digest line into `retrieve.sh` (Step 4a)
- g-001-122 — the `--infer` scope boundary for goals that skip retrieval (Step 5b)
- `.claude/skills/aspirations-execute/SKILL.md` — consumer of this rationale
