<!-- /review-hypotheses Mode 2: read by .claude/skills/review-hypotheses/SKILL.md only when it runs --learn. Moved there verbatim from the skill (LLM-reduction item 65, 2026-12-18) so a load in another mode does not carry this body. -->

## Mode 2: Learn (`--learn`)

Processes resolved hypotheses that have NOT yet been reflected on. This is the learning phase — it calls `/reflect` to generate ABC chains, violation tracking, and pattern updates.

### Step 1: Load the Work List

```
Bash: py -3 core/scripts/reflection-ownership-split.py --worklist
wl = parsed JSON
IF wl.degraded: report wl.error and stop. A failed read is not an empty queue.
IF wl.actionable and wl.held are both empty: go to Step 3.

# One read of `pipeline-read.sh --unreflected`, kept to reflectable records
# (outcome CONFIRMED/CORRECTED, core/scripts/_reflectable.py), split by owner
# (Step 1.6), `actionable` sorted by surprise, highest first. Each entry:
# {id, bucket, outcome, surprise, horizon, path}.

FOR EACH entry WHERE path == "micro-direct" (horizon micro, g-335-664):
    Reflect it via Step 2.5's direct path (write `lesson`, then
    `pipeline-update-field.sh <id> reflected true` + `reflected_by <agent>`),
    NOT via /reflect --on-hypothesis: its Step 0.5 aborts on a micro record,
    which then returns every run (a PERMANENT flag loop). --batch-micro reads
    working memory, so it cannot reach a record already in the pipeline.
Entries with path == "reflect" go to Step 2.
```

### Step 1.6: Ownership Gate (MANDATORY — g-115-10004)

guard-5623: a record a LIVE other agent resolved is not yours to reflect.
Reflecting it anyway raced a conflicting ABC chain, and the loser is silent by
construction (measured 2026-09-15: 7 of 19 records reflected fleet-wide in one
day were reflected by a non-owner). The script applies the shared predicate:
`bucket` is `mine`, `unowned` or `reclaimable` (owner dormant/retired, or alive
but past 72h since resolved_at); a `held` record is never in `actionable`.

```
IF wl.reclaim_line:
    Announce BEFORE reflecting, so the owner can object while it still matters:
    echo "{wl.reclaim_line}" | \
      Bash: board-post.sh --channel coordination --type status --tags "reflection-reclaim,{AGENT_NAME}"

IF wl.held is non-empty:
    REPORT each entry's id, resolved_by and liveness — do NOT summarize to a
    count. An unreported abstention is indistinguishable from not having
    looked, and naming the owner is what lets a later sweep see a queue grow.
```

### Step 2: Reflect on Each Hypothesis

For each `wl.actionable` entry with `path == "reflect"` (a `held` record
is never in the list):

```
1. Bash: pipeline-read.sh --id {id}  (loads the full resolved record)
2. invoke /reflect --on-hypothesis {hypothesis-id}
   This generates:
   - ABC chain (Antecedent-Behavior-Consequence)
   - Textual reflection
   - Violation tracking (if wrong)
   - Source assessment
   - Encoding score
   - Pattern signature updates
3. After /reflect completes successfully:
   - Bash: pipeline-update-field.sh {id} reflected true
     (auto-sets reflected_date to today)
```

### Step 2.5: Differentiated Extraction Handoff

When calling /reflect for each unlearned resolution:
- Pass the hypothesis outcome (CONFIRMED/CORRECTED) to /reflect
- /reflect will use differentiated extraction (confirmed → strategy validation, corrected → preventive guardrails)
- After /reflect completes, verify that:
  - A reasoning bank entry was created via `reasoning-bank-read.sh --id rb-NNN`
  - For corrected outcomes: a guardrail was added via `guardrails-read.sh --id guard-NNN`
- If /reflect did not create expected entries, create them directly. A lesson the
  Lesson Regression Check withheld is an expected absence: do not create it.
  - Reasoning bank entry: pipe JSON to `reasoning-bank-add.sh` (stdin).
    Required JSON fields: `title`, `content`, `category`, `type`, `when_to_use`,
    `tags`, **`applies_to`** (one of `any|framework|domain|specific`).
    Hypothesis-derived entries: pick `applies_to` by hypothesis subject —
    framework-quality / pipeline-coordination hypotheses → `framework`;
    deployment-domain hypotheses (the specific services, products, or
    workflows this agent is deployed into) → `domain`; methodology
    insights (calibration, pattern-recognition) → `any`; single-record
    diagnostic with no transferable shape → `specific`.
  - Guardrail entry: pipe JSON to `guardrails-add.sh` (stdin)

### Step 3: Report

```
Bash: echo "learn: reflected {n} ({ids}); micro-direct {m}; reclaimed {r}; held {h}"
```
