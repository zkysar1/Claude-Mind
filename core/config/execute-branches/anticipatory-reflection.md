<!-- Body of /aspirations-execute's Phase 3.96 and its Phase 4.1 consumer. Moved verbatim from .claude/skills/aspirations-execute/SKILL.md (LLM reduction, research item 44, 2026-12-18) so the common path stops loading it. Read only for a deep goal with anticipatory_reflection.enabled on, and by Phase 4.1 when an anticipation entry exists. -->

## Phase 3.96: Anticipatory Reflection (Devil's Advocate)

Before executing a DEEP goal, predict the 1–4 most likely ways it will fail and record
them — priming mitigation during execution AND producing an anticipation-accuracy signal
that calibrates over time (the sibling of Phase 3.95 depth-calibration). Design + schema:
`world/conventions/anticipated-failures.md` (g-306-22 / g-306-07). Engine (Phase B):
`core/scripts/anticipated-failures.py` + add/read/update wrappers. DORMANT by default —
Gate 2 flag off = zero behavior change (bravo g-306-30 ship condition).

```
# Gate 1: deep goals only, by the tier Phase 3.95 printed (exit 3: none).
IF tier != "deep": SKIP   # no anticipation for routine/standard

# Gate 2: feature flag — the single off-ramp. Read core/config/aspirations.yaml →
# anticipatory_reflection.enabled. Treat a MISSING key (or any read error) as false —
# fail-safe to dormant (bravo g-306-30 ship condition: a missing key must read false,
# never error). Env override GATE_3_96_ENABLED wins when set truthy.
IF anticipatory_reflection.enabled is not true (default false when key absent): SKIP   # dormant — the default on ship

# Ground the prediction in how this goal CLASS has failed before.
Bash: retrieve.sh --category "{goal.category} failure modes" --depth shallow
  → pattern_signatures[] + reasoning_bank[] describing prior failures in this category

# LLM step: name 1–4 of the MOST-LIKELY failure modes for THIS goal, grounded in:
#   - the goal's verification.checks (what would make each check fail)
#   - retrieved prior failures in this category (pattern_signatures / rb)
#   - the goal's blast radius (core-loop edits → regression in adjacent code, etc.)
# Each mode MUST be specific and falsifiable. "it might not work" is NOT a failure mode;
# "testSymmetry regresses because the zero-clamp is too aggressive" IS.
# Build a 1..4-element list; each element: {id:"af-N", mode, why,
#   signal (the observable that CONFIRMS this failure), mitigation (optional)}.
Bash: echo '<entry-json: goal_id, aspiration_id, category, estimated_depth:"deep", anticipated:[1..4 modes]>' | bash core/scripts/anticipated-failures-add.sh
Output: "Anticipated {N} failure mode(s) for {goal.id}: {short mode labels}"
```

## Phase 4.1: anticipation consumer

Runs from Phase 4.1, after the guardrail consultation and error response.

```
# ── Anticipation consumer (g-306-22 Phase C / design §4) — closes the Phase 3.96 loop ──
# REUSES the error signal computed above (guardrail consultation + infra error alerts +
# test failures) — NO new error-collection. No-op when no entry exists (Gate 2 flag was
# off, or the goal was not deep), so it is dormant exactly when Phase 3.96 is.
Bash: af_entry=$(bash core/scripts/anticipated-failures-read.sh {goal.id})   # record JSON, or "null"
IF af_entry != "null" AND af_entry.outcome is null:
    errors_observed = the actual error signatures from THIS execution's error-response
                      path above (empty list when the goal ran clean)
    FOR each anticipated mode in af_entry.anticipated:
        HIT  if its `signal` matches an observed error (substring / LLM-judgment, NOT ==)
        MISS otherwise
    surprises     = observed errors matching NO anticipated mode
    clean_success = (errors_observed is empty)
    # anticipation_score is computed by Phase D (reflect-on-self §5), NOT here — emit 0.0.
    Bash: echo '<outcome-json: executed_at, errors_observed[...], hits[af-N...], misses[af-N...], surprises[...], anticipation_score:0.0, clean_success>' | bash core/scripts/anticipated-failures-update.sh {goal.id}
    Output: "Anticipation {goal.id}: {H} hit / {M} miss / {S} surprise"
```
