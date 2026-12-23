# Collaborative Goal Agent-Leg Digest

Referenced from `.claude/skills/aspirations-verify/SKILL.md` → "Collaborative Goal
Agent-Leg Terminal State (g-305-04)". Loaded on demand — never in the hot path.
It applies only to a goal whose `participants` include `user` and whose
`verification.outcomes_agent_leg` is a non-empty list; every other goal skips it.

Moved word for word from the skill on 2026-12-18 (LLM-reduction item 93), so the
branch is read only by the goals it applies to.

## Collaborative Goal Agent-Leg Terminal State (g-305-04)

Fires BEFORE Q1/Q2/Q3, ONLY for a collaborative goal that declares an agent
leg. Lets the agent close its own leg cleanly instead of inventing closure
justification for the user-gated portion (the US-04 anti-pattern: zeta hedged
g-250-80 closure twice because the schema forced "agent done, user pending"
through the single `outcomes` field). Backward-compatible: goals without
`verification.outcomes_agent_leg`, or non-collaborative goals, skip this branch
entirely and verify exactly as before.

```
IF "user" in (goal.participants or []) AND goal.verification.outcomes_agent_leg is a non-empty list:
    # Evaluate ONLY the agent-leg outcomes against in-hand artifacts -- these
    # are the criteria the agent can satisfy WITHOUT the user. Apply the same
    # artifact-checking rigor as Q1 (cite the concrete artifact per outcome;
    # no hedging on observed evidence, communication-clarity.md Rule 6).
    agent_leg_met = every entry in outcomes_agent_leg is satisfied by a cited artifact
    IF agent_leg_met:
        # VALID TERMINAL STATE -- "agent-leg-complete". The agent leg is the
        # authoritative closure criterion for the agent's portion. The user leg
        # (outcomes minus outcomes_agent_leg) is tracked SEPARATELY via
        # user_leg_scope + any follow-up goal -- NOT hedged into this closure
        # and NOT a reason to hold the goal pending.
        all_passed = true
        status = completed
        outcome_note = "agent-leg-complete; user-leg pending (user_leg_scope: <scope or participants:[...,user]>)"
        Assert (Rule 6 form): "Agent leg complete because <artifact> satisfies each
          outcomes_agent_leg entry; user leg (<remaining outcomes>) remains pending,
          tracked via user_leg_scope -- closing agent-leg-complete, not hedged."
        Bash: echo '{"entry_type":"finding","goal_id":"<goal.id>","content":"agent-leg-complete terminal state: agent outcomes met, user leg pending"}' | bash core/scripts/execution-diary.sh append
        SKIP Q1/Q2/Q3 -- agent-leg closure is established. Proceed to streak/attribution (Phase 5.3).
    ELSE:
        # The agent's OWN leg is not done yet -- fall through to the standard
        # Q1/Q2/Q3 escalation below (do not close on a partial agent leg).
        Continue to Empty-Checks Escalation Protocol.
```
