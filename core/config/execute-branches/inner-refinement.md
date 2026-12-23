<!-- Body of /aspirations-execute's Phase 4 Inner Refinement loop (Self-Refine, ). Moved verbatim from .claude/skills/aspirations-execute/SKILL.md (LLM reduction, research item 421, 2026-12-22) so the common path stops loading it. Read only when the goal carries a non-null inner_refinement block, right after Phase 4's primary action produced `result`. -->

## Phase 4: Inner Refinement (Self-Refine)

```
# ── Inner Refinement (Self-Refine, g-306-10 / BRD Gap 4) ───────────────────
# OPTIONAL same-LLM generate -> critique -> regenerate loop on the artifact
# `result` just produced. Gated on goal.inner_refinement; ABSENT or null = OFF,
# so goals without the block behave EXACTLY as before (no extra passes, no cost).
# The pass count is clamped to INNER_REFINEMENT_MAX_ITERS_CAP (=5, defined in
# core/scripts/aspirations.py) -- this clamp is the EXECUTION-SIDE termination
# guarantee: it holds even if the goal reached the queue via the daemon write
# path, whose _validate_goal does NOT range-check max_iters (guard-547 split).
# Schema + worked example: core/config/conventions/goal-schemas.md "Inner Refinement".
IF goal.inner_refinement is not null:
    ir = goal.inner_refinement
    cap = INNER_REFINEMENT_MAX_ITERS_CAP        # = 5; mirrors the aspirations.py constant
    max_passes = min(int(ir.max_iters), cap)    # defensive clamp -- never trust stored max_iters past cap
    satisficed_when = ir.satisficed_when        # non-empty stop predicate (CLI-validated)
    outcomes = (goal.verification.outcomes if goal.verification else []) or []
    Output: "▸ INNER-REFINEMENT: {max_passes}-pass cap, stop-when=\"{satisficed_when}\""
    FOR pass_n in 1..max_passes:
        # CRITIQUE: the SAME LLM critiques `result` against the goal's
        # verification.outcomes (+ checks where present). No external grader --
        # self-feedback per Self-Refine 2303.17651.
        critique = LLM critique of `result`:
            "List each verification outcome this artifact does NOT yet satisfy,
             with the specific gap. If all outcomes are satisfied AND
             satisficed_when ({satisficed_when}) is met, reply exactly SATISFICED."
        IF critique == "SATISFICED":
            Output: "▸ INNER-REFINEMENT: satisficed at pass {pass_n}/{max_passes} -- stopping"
            BREAK
        # REGENERATE: revise `result` to close ONLY the named gaps (no scope
        # creep -- implementation-discipline). Carry the improved draft forward.
        result = LLM regenerate `result` addressing each gap named in `critique`
        Output: "▸ INNER-REFINEMENT: pass {pass_n}/{max_passes} regenerated"
    # Loop exits on SATISFICED or after max_passes (the clamp) -- ALWAYS terminates.
    # If the primary action already persisted the artifact at first-draft time,
    # re-persist the final refined `result` so Phase 5 verify reads the improved
    # version, not the pre-refinement draft.
# ── End Inner Refinement ───────────────────────────────────────────────────
```
