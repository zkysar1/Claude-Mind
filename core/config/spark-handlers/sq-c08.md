# Spark handler: Failure Stepping-Stone Spark Handler (OMNI-EPIC-inspired)

Read by `/aspirations-spark` only when sq-c08 fires on a goal; its "Question handlers" table points here. It lives outside the skill so a spark pass loads only the handlers whose question fired.

**sq-c08** (candidate): "Did this goal fail in a way that suggests an easier stepping-stone variant?"

Inspired by OMNI-EPIC's failure-informed difficulty adjustment (arXiv 2405.15568):
when a task fails, generate an easier variant rather than retrying or abandoning.
This creates natural curriculum progression without explicit difficulty parameters.

When sq-c08 fires after a FAILED goal:
1. Analyze the failure mode:
   - Was it too ambitious? (scope exceeded current capability level)
   - Was it missing prerequisites? (knowledge gap, infrastructure dependency)
   - Was it unclear? (poorly specified, ambiguous verification criteria)
   - Was it blocked by external factors? (user action needed, service unavailable)

2. If the failure suggests a simpler version would succeed:
   Generate a stepping-stone goal that:
   - Addresses the SAME domain/category as the failed goal
   - Has reduced scope (narrower question, smaller artifact, fewer components)
   - Includes the prerequisite the original was missing
   - Explicitly references the failed goal in description:
     "Stepping stone for {failed.title} — {what makes this version simpler}"

3. Add via aspirations-add-goal.sh to the same aspiration:
   ```
   echo '{"title":"Stepping stone: {simpler variant title}","description":"Easier variant of {failed.id}: {failed.title}. {what makes this simpler}. Original failure mode: {failure_analysis}.","priority":"{same as failed}","category":"{failed.category}","participants":["agent"],"origin_signal":"unblock:{failed.id}"}' | Bash: aspirations-add-goal.sh --source {source} {asp.id}
   ```

4. Log: `echo '{"date":"<today>","event":"stepping_stone_created","details":"Easier variant of {failed.id} → {new.title}","trigger_reason":"sq-c08 failure stepping-stone"}' | bash core/scripts/evolution-log-append.sh`

5. Count sq-c08 as fired (spark-record's `--fired`)

**When NOT to create a stepping stone:**
- Failure was due to infrastructure issues (transient — retry is appropriate)
- Failure was due to blocked_by dependency (wait, don't simplify)
- The goal is already a stepping stone (avoid infinite regression)
- The failed goal's title starts with "Stepping stone:" → SKIP
