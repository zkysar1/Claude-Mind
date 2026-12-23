# Episode Chain Protocol — MR-Search Retry with Reflection

Extracted from `.claude/skills/aspirations-execute/SKILL.md`. Loaded on-demand via
`load-episode-chain-protocol.sh` when Phase 4-post classification yields a
deep-outcome failure eligible for retry.

After Phase 4-post outcome classification, before proceeding to Phase 4.0/4.1,
check if this goal should be retried with accumulated reflection context.
Inspired by MR-Search (arXiv 2603.11327): chaining N attempts with structured
self-reflection between each episode enables the agent to learn *through*
failure within the same problem context.

## Protocol

```
# Determine if chaining should activate
# GUARD: Never chain infrastructure failures — Phase 4.0 owns the blocker protocol.
chain_trigger = false
IF result is INFRASTRUCTURE_UNAVAILABLE or RESOURCE_BLOCKED:
    chain_trigger = false  # Let Phase 4.0 handle infrastructure failures
ELIF outcome_class == "deep" AND NOT goal_succeeded:
    IF "failed" in episode_chaining.chain_on_outcomes (core/config/aspirations.yaml):
        chain_trigger = true

IF chain_trigger:
    Bash: episode-chain-step.sh decide --goal-id {goal.id}
    # Reads zone DIRECTLY from agents/<agent>/session/context-budget.json (never a
    # working-memory mirror, guard-157) and the cap from
    # episode_chaining.context_zone_override[zone]; counts this goal's episodes in
    # the episode_chain WM slot. No synthesized default: a missing budget file or
    # an uncovered zone returns action "error" (surface it loudly; no retry).
    # Quote its "banner" line in your text before the chain decision (required).

    IF action == "retry":
        # ── Structured mini-reflection between episodes ───────────────
        # MR-Search's core insight: explicit reflection between attempts
        # enables cross-episode exploration improvement.
        # The agent asks itself four questions:
        #   1. What went wrong or was unexpected?
        #   2. What assumptions were violated?
        #   3. What should I try differently next time?
        #   4. For violated assumptions: are there deeper inherited assumptions in
        #      my framing of this goal? Strip to ground truth and rebuild approach.
        Write the episode in your own words, then record it:
        echo '{"approach": "1-2 sentence summary of approach taken",
               "outcome": "<result.outcome_summary or failed>",
               "key_observations": ["what happened", "what was unexpected"],
               "reflection": "<answers to the four questions>"}' \
          | Bash: episode-chain-step.sh record --goal-id {goal.id} --source {source} --max-episodes {max_episodes}
        # Numbers and timestamps the episode, writes the episode_chain WM slot and
        # the goal's episode_history, appends the approach_change diary breadcrumb
        # (postcompact-restore surfaces it), and sets the goal back to in-progress.
        Output: the "line" it prints; Log: "Episode {episode}: Reflection: <reflection>"

        # ── Re-execute with accumulated context ───────────────────────
        # The execution preamble for the next attempt includes ALL prior
        # episodes + reflections. This is MR-Search's context accumulation:
        #   goal → episode₀ → reflection₀ → episode₁ → reflection₁ → ...
        → re-execute goal.skill with episode_chain.episodes as execution context
        → return to Phase 4-post with new result (episode chain protocol re-evaluates)

    ELIF action == "max-reached":
        # decide already cleared the episode_chain WM slot.
        Output: "▸ EPISODE CHAIN: Max attempts ({max_episodes}) reached — accepting final outcome"

ELSE:
    # No chaining needed — clear any stale episode chain for this goal
    Bash: episode-chain-step.sh clear --goal-id {goal.id}
```
