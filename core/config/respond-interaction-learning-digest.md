# Respond Interaction-Learning Digest (Sub-steps 7.5a to 7.5d)

Referenced from `.claude/skills/respond/SKILL.md` Step 7.5. Loaded on demand — only when
the Notability Assessment there notes an INSIGHT, FEEDBACK, HYPOTHESIS or OPS_GOTCHA,
never in the hot path. Moved word for word from the skill; Sub-step 7.5e and 7.5f's detection
step stay in the skill (7.5f's steps 2-6 are in `core/config/respond-review-findings-digest.md`,
and the Ownership Boundaries in `core/config/rationale/respond.md`).

### Sub-step 7.5a: Reasoning Bank / Guardrail Creation

**From INSIGHT → consider reasoning bank entry:**

1. Determine relevant category from conversation topic
2. Dedup: `Bash: reasoning-bank-read.sh --category {category}` — scan for semantic overlap
3. If existing entry covers it: `Bash: reasoning-bank-increment.sh {entry.id} utilization.times_helpful` → done
4. Otherwise create:
   ```
   echo '<JSON>' | bash core/scripts/reasoning-bank-add.sh
   ```
   JSON structure (`id` and `created` are auto-set by the script — omit
   both; capture the assigned id from stdout, which prints the full
   record JSON):
   ```json
   {
       "title": "User insight: {brief title}",
       "type": "user_provided",
       "category": "{relevant category}",
       "content": "{user's insight with agent interpretation}",
       "applies_to": "<any|framework|domain|specific>",
       "when_to_use": {
           "conditions": ["{when this applies}"],
           "category": "{category}"
       },
       "tags": ["user-provided"]
   }
   ```
   `applies_to`: pick by content scope — `any` for cross-cutting methodology,
   `framework` for lessons about THIS framework's skills/scripts/gates, `domain`
   for this agent's deployment-domain specifics (services, products, workflows
   it interacts with), `specific` for single-incident.

**From FEEDBACK → consider guardrail:**

1. Dedup: `Bash: guardrails-read.sh --category {category}` — scan for semantic overlap
2. If existing guardrail covers it: `Bash: guardrails-increment.sh {guard.id} utilization.times_active` → done
3. Otherwise create:
   ```
   echo '<JSON>' | bash core/scripts/guardrails-add.sh
   ```
   JSON structure (`id` and `created` are auto-set by the script — omit
   both; capture the assigned id from stdout):
   ```json
   {
       "rule": "{what to do or avoid, derived from user's guidance}",
       "category": "{relevant category}",
       "trigger_condition": "{when this guardrail applies}",
       "source": "user-interaction"
   }
   ```

**From OPS_GOTCHA → reasoning bank entry (and optionally guardrail):**

Operational gotchas are procedural friction knowledge that causes repeated pain
across sessions (error patterns, environment quirks, debugging lessons). These
get MANDATORY encoding — the whole point is to stop re-discovering them.

1. Determine relevant category from conversation topic
2. Dedup: `Bash: reasoning-bank-read.sh --category {category}` — scan for semantic overlap
3. If existing entry covers it: `Bash: reasoning-bank-increment.sh {entry.id} utilization.times_helpful` → done
4. Otherwise create:
   ```
   echo '<JSON>' | bash core/scripts/reasoning-bank-add.sh
   ```
   JSON structure (`id` and `created` are auto-set; capture the assigned
   id from stdout):
   ```json
   {
       "title": "Gotcha: {brief title}",
       "type": "user_provided",
       "category": "{relevant category}",
       "content": "{user's operational lesson with context and resolution}",
       "applies_to": "<any|framework|domain|specific>",
       "when_to_use": {
           "conditions": ["{error pattern, symptom, or trigger scenario}"],
           "category": "{category}"
       },
       "tags": ["user-provided", "ops-gotcha"]
   }
   ```
   `applies_to`: ops gotchas about external services/domain infra → `domain`;
   framework-internal gotchas → `framework`; cross-cutting → `any`.
5. IF the gotcha is prescriptive ("always do X" / "never do Y") → ALSO create a guardrail:
   ```
   echo '<JSON>' | bash core/scripts/guardrails-add.sh
   ```
   ```json
   {
       "rule": "{the prescriptive rule from the user's gotcha}",
       "category": "{relevant category}",
       "trigger_condition": "{when this gotcha applies}",
       "source": "user-interaction",
       "tags": ["ops-gotcha"]
   }
   ```

Not every insight needs a reasoning bank entry and not every piece of feedback needs
a guardrail. Use judgment — create artifacts for things that are **reusable across
future interactions**, not one-off clarifications. OPS_GOTCHA is the exception:
always encode these — the user shared them specifically because they keep getting lost.

### Sub-step 7.5b: Hypothesis Formation

**From HYPOTHESIS → consider pipeline record:**

1. Dedup: `Bash: hypothesis-corpus.sh --stage active,discovered --brief` (rc>0: `pipeline-read.sh --stage` per stage)
2. If existing hypothesis covers it → skip
3. Otherwise create:
   ```
   echo '<JSON>' | bash core/scripts/pipeline-add.sh
   ```
   JSON structure:
   ```json
   {
       "id": "{today}_{slug-from-prediction}",
       "title": "{user's prediction (80 chars max)}",
       "stage": "discovered",
       "horizon": "{short|long — based on when testable}",
       "type": "{high-conviction|exploration}",
       "confidence": 0.6,
       "position": "{user's stated belief}",
       "formed_date": "{today}",
       "category": "{relevant category}",
       "rationale": "User shared this prediction during interaction: {user's words}"
   }
   ```
   - Type: `high-conviction` if user was certain, `exploration` if uncertain
4. If RUNNING and a best-fit aspiration exists: also create evaluation goal via
   `echo '<JSON>' | bash core/scripts/aspirations-add-goal.sh <asp-id>` with
   `skill: "/review-hypotheses --hypothesis {hypothesis_id}"`

Only form hypotheses from claims that are genuinely testable — "I think X causes Y"
qualifies, but "I think we should do Z" is a directive (Step 5), not a hypothesis.

### Sub-step 7.5c: Experience Archival

If any artifacts were **created** (not just strengthened), archive the interaction in one call.
The script makes the id, writes the .md (front matter carries `type` and `category`, so a row can be
rebuilt from the file alone: `experience.md`, "Registering a Relayed Record"), indexes it via
`experience-add.sh` and reads the row back. Exit 0 landed; 4 `no_claim`: relayed to the claim
holder, do no more (stdout "detail" says if it was not); 3 not landed: say so.

```bash
bash core/scripts/experience-record.sh --type user_interaction --slug "{brief topic}" \
  --category "{relevant category}" --summary "Interaction learning: {what was learned}" \
  --nodes "{nodes consulted in Step 4}" --anchor user-statement --body-file - <<'EXP'
## user-statement
{relevant user message text — the parts that triggered learning}

## Agent Response Summary
{1-2 sentence summary of what the agent responded}

## Artifacts Created
{list: rb-NNN, guard-NNN, hypothesis ID, or "strengthened existing {id}"}
EXP
```

### Sub-step 7.5d: Journal Entry

If any learning occurred (artifacts created OR strengthened):

Append to journal via `echo '<JSON>' | bash core/scripts/journal-add.sh` or
`bash core/scripts/journal-merge.sh` if session entry exists:

```
## {timestamp} — Interaction Learning
Topic: {conversation topic}
Artifacts: {list of created/strengthened artifact IDs}
```
