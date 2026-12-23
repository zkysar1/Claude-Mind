# Spark: Aspiration-Level Spark

Referenced from `.claude/skills/aspirations-spark/SKILL.md` → "Aspiration-Level
Spark (when entire aspiration completes)", the `run_aspiration_spark()` trigger.
`.claude/skills/aspirations-complete-review/SKILL.md` runs
`run_aspiration_spark(goal.aspiration)` in Phase 7, when an aspiration is
functionally complete, and in Phase 7 (continued), when it is fully complete.
Loaded on demand — never in the hot path: a spark pass after an ordinary goal
never opens this file.

Moved word for word from the skill on 2026-12-22 (LLM-reduction item 428), so
every spark load reads about 0.85 KB less. The trigger and the step heading stay
in the skill, so the call still resolves there if this file is never read.

```
Ask these 3 questions:
1. What did we learn from completing this entire aspiration?
   → Write reflection to journal
2. Does this completion unlock a new strategic direction?
   → YES: Create new aspiration via gap analysis
3. Should the system's self-model update?
   → YES: Update meta/meta-knowledge/_index.yaml
4. Did completing this aspiration teach us something about HOW we generate aspirations?
   → IF yes:
       Bash: curriculum-contract-check.sh --action allow_meta_edits
       IF permitted: Read via meta-read.sh and update via meta-set.sh: aspiration-generation-strategy.yaml with learned heuristic.
     Bash: echo '{"date":"<today>","event":"aspiration_meta_learning","aspiration":"<asp-id>","insight":"<insight>"}' | meta-log-append.sh

Replacement aspiration generation is handled by Phase 7 archival in aspirations/SKILL.md
(with --plan for full planning treatment). Do NOT duplicate generation here.
```
