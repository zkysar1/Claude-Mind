<!-- Body of /reflect-on-outcome's Hypothesis mode Step 2.6c (Counterfactual Rollout) past its gate: the SIMULATE, LABELING and EXTRACT parts. Moved verbatim from outcome-hypothesis-1.md (LLM reduction, research item 457, 2026-12-22) so a run whose gate does not pass stops loading it. Read only once the Step 2.6c gate in outcome-hypothesis-1.md passes (high_surprise OR high_cost); never on a skipped gate or the session-horizon path. -->

## Step 2.6c, past the gate: Simulate, Label, Extract

```
# SIMULATE — hold the Antecedent (Step 2 abc_chain.antecedents) FIXED; vary
# only the Behavior. Generate 1-2 plausible alternative actions the agent
# could have taken at the same antecedent (a different decision, source,
# confidence, or sequencing).
FOR each of 1-2 plausible alternative behaviors:
    counterfactual:
      alternative_behavior: "Had I done {X} instead of {actual behavior}"
      predicted_consequence: "{Consequence'} — SIMULATED prediction, not observed"
      actual_consequence:    "{the real Consequence from Step 2}"
      delta:                 "{what the alternative would have changed + the transferable lesson}"

# LABELING (MANDATORY — verify-before-assuming "Causal Attribution Claims",
# and the rule:.claude/rules/verify-before-assuming.md). Every counterfactual
# is a SIMULATED prediction, never an observed outcome:
#   - Phrase predictions as "predicted (simulated)" / "would likely" — NEVER
#     "would have {X}" stated as established fact.
#   - The reasoning-bank entry MUST carry tags including "simulated" so a
#     later reader never mistakes the delta for a real resolution.
#   - A simulated delta MUST NOT enter the accuracy stats (Step 7), the
#     belief registry (Step 7.6), or pattern-signature outcomes (Step 7.5).
#     It is extraction-only.

# EXTRACT — only when a counterfactual yields a reusable lesson (the
# alternative was clearly better or worse for a TRANSFERABLE reason). A
# counterfactual that merely restates the actual outcome records nothing.
IF a counterfactual produced a transferable lesson:
    echo '<JSON>' | bash core/scripts/reasoning-bank-add.sh
      # `id`/`created` auto-set — omit both; capture id from stdout.
      # Fields: title, content (the delta + lesson, predictions labeled
      # simulated), type ("failure" for the typical what-should-have-happened
      # pitfall shape — the g-306-23 failure→counterfactual extraction pairing;
      # use "success" ONLY when the rollout VALIDATES the taken path against a
      # worse simulated alternative. The validator enum is {success, failure,
      # user_provided}; a bare type "counterfactual" is REJECTED
      # (validation_failed, observed live 2026-07-12 g-001-08), same class as
      # Step 2.6 "contrastive". The MANDATORY tags below carry the semantics),
      # applies_to (REQUIRED: any|framework|domain|specific), category,
      # source_hypothesis, when_to_use, tags (MUST include "simulated",
      # "counterfactual"),
      # poignancy (typically 4-6 — simulated signal is weaker than an observed
      # outcome; do NOT over-rate a counterfactual above a real resolution).
    Log: "COUNTERFACTUAL ROLLOUT: {N} simulated alternative(s) for {hypothesis_id} (gate: {high_surprise|high_cost})"
ELSE:
    Log: "Step 2.6c: counterfactual(s) explored, no transferable lesson — nothing recorded"
```
