<!-- Body of /reflect-on-outcome's Hypothesis mode, part 2 of 2 (Steps 3 to 8.5 and the tree update protocol); part 1 is outcome-hypothesis-1.md. Moved verbatim from .claude/skills/reflect-on-outcome/SKILL.md (LLM reduction, research item 43, 2026-12-18) so the other modes stop loading it. Read only when the skill runs with --on-hypothesis, after part 1. -->

## Step 3: Generate Textual Reflection

Write a structured reflection (this becomes episodic memory):

```yaml
reflection:
  hypothesis_id: "2026-03-15_record-slug"
  date: "2026-03-20"
  level: 0  # episode-level
  expected: "YES at 0.75 confidence"
  actual: "NO"
  confirmed: false
  surprise_level: 8
  what_i_hypothesized_and_why: "..."
  what_actually_happened: "..."
  what_i_missed: "..."
  what_i_would_do_differently: "..."
  what_i_got_right: "..."
  confidence_calibration_note: "I was 75% confident but wrong — overconfident"
  skill_chain_assessment: "Research was insufficient — should have used deep evaluation"
  source_assessment:
    - source: "source-id"
      reliable_this_time: true/false
  pattern_identified: "Description of any pattern this fits"
  category: "politics/crypto/sports/..."
  poignancy: 8  # 1-10, higher = more significant for learning
  divergent_alternatives:  # from Step 2.8, empty if skipped
    - lens: "What is the OPPOSITE..."
      explanation: "..."
      plausibility: 0.6
      testable: true
  creative_lens_finding: "One-sentence highest-value finding from creative lens questions"
```

## Step 3.5: Domain-Specific Reflection (with Creative Lens Supplement)

1. Read `core/config/reflection-templates.yaml`
2. Look up the hypothesis's category in `domain_templates`
3. Use category-specific questions instead of default questions
4. If category not found in `domain_templates`, use the `default` template
5. The template's `focus` field guides the overall reflection emphasis
6. **Creative Lens**: Only if Step 2.8 did NOT already run (i.e., `divergent_context` is empty):
   Read `creative_lens` template from the same file.
   Ask EACH creative_lens question about this outcome.
   For each creative_lens answer that generates a non-trivial insight:
   - Append to the reflection's `creative_lens_findings` list
   - If the insight suggests a testable prediction: add to micro_hypotheses in
     working memory WITH the REQUIRED resolves_when (the concrete later signal
     that settles it) + consumer (which decision/encoding uses the resolution)
     fields (g-303-34) — same shape as the Step 2.8 divergent filing above. If no
     concrete settling signal exists, do NOT file the micro-hyp (it is noise).
   Log: "Creative lens: {N}/{total} questions produced findings"
   IF Step 2.8 already ran: Log: "Creative lens: skipped (already ran in Step 2.8)"

## Step 4: Track Violation (if hypothesis was wrong)

If the hypothesis was corrected, append to `world/knowledge/patterns/violations.md`:

```markdown
### YYYY-MM-DD: record-slug
- **Hypothesis**: YES at 75% confidence
- **Actual**: NO
- **Surprise level**: 8/10
- **What I expected and why**: ...
- **What actually happened**: ...
- **Root cause category**: [see categories below]
- **Lesson**: ...
- **Times this cause category has occurred**: N (run Step 5's call with --violation-cause BEFORE writing this entry; N is its `occurrence`)
- **Confidence in lesson**: 0.4 (low for first occurrence, grows with reinforcement)
```

Root cause categories:
- `polling-error` — Source data was wrong
- `resolution-ambiguity` — Outcome resolved differently than expected
- `black-swan` — Unpredictable event occurred
- `information-lag` — We had stale information
- `overconfidence` — We were too sure about insufficient evidence
- `model-error` — Our reasoning framework was flawed
- `crowd-was-right` — We were contrarian and wrong
- `timing-error` — Right direction, wrong timeframe

## Step 5: Update Source Tracking

One locked write to `world/sources.yaml` (never read-modify-write it by hand):

```
Bash: source-reliability-record.sh --hypothesis <id> [--violation-cause <category>]   # CORRECTED: Step 4's cause
```

With `source_validation` on the record (the Source Agreement path), its sources are scored: a YES verdict is right on
CONFIRMED, NO on CORRECTED, UNCLEAR is no signal. It bumps total_signals and correct_signals, recomputes reliability,
sets last_seen, counts times_in_unanimous, times_in_contested and times_was_minority, and adds the category. Without
it (legacy path), name each information source the hypothesis used and whether it was right:
`--source <id>:right` or `--source <id>:wrong`, once per source.

## Step 6: Append to Journal

Write reflection to `agents/<agent>/journal/YYYY/MM/YYYY-MM-DD.md`:

```markdown
## Reflection: {record-slug}

**Result**: {Confirmed/Corrected} — hypothesized {YES/NO} at {confidence}%, actual {outcome}
**Surprise**: {N}/10
**Key lesson**: {one-liner lesson}
**Pattern**: {pattern identified or "none yet"}
**Sources used**: {list with reliability assessment}
**Would change**: {what we'd do differently}
```

## Step 7: Accuracy Reflection

Assess whether confidence was calibrated correctly relative to the outcome:

```
Read the hypothesis's reasoning_summary, edge_basis, key_assumption

Accuracy dimensions to assess:
1. Confidence calibration — was our stated confidence appropriate?
   - If CONFIRMED at low confidence (<60%): underconfident — raise confidence for similar cases
   - If CORRECTED at high confidence (>80%): overconfident — lower confidence or add checks
   - If CONFIRMED at high confidence: well-calibrated — reinforce approach
   - If CORRECTED at low confidence: expected variance — no adjustment needed

2. Category accuracy — is this category performing well or poorly?
   - Track accuracy per category over time
   - Flag categories with accuracy < 40% as underperforming
   - Flag categories with accuracy > 70% as strengths

3. Reasoning → Outcome link (CRITICAL for learning):
   - Read reasoning_summary: WHY did we hypothesize this way?
   - Read edge_basis: WHAT created our information edge?
   - Read key_assumption: What could go wrong?
   - If CONFIRMED: Was our reasoning actually right, or did we get lucky?
     - Did the edge_basis hold?
     - Was the key_assumption validated?
   - If CORRECTED: WHY were we wrong?
     - Did the key_assumption fail? → Log as "assumption_failure"
     - Was the edge_basis invalid? → Log as "edge_basis_failure"
     - Was it random/unpredictable? → Log as "variance"
   - If root cause is "model-error" or "overconfidence":
     Apply first-principles analysis to the hypothesis category:
     1. What assumptions did we inherit about this category?
     2. Which are verifiable vs inherited?
     3. Rebuild the category mental model from verified facts only
     4. Log what changed — this becomes the guardrail/reasoning bank content
   - Track edge_basis success rates over time
   - This feeds directly into strategy evolution:
     - If an edge_basis has < 40% success rate → STOP relying on it
     - If an edge_basis has > 70% success rate → INCREASE confidence when using it

Write accuracy reflection to journal alongside hypothesis reflection.
Include: "Reasoning: {reasoning_summary} | Edge: {edge_basis} | Result: {outcome} | Lesson: {lesson}"
```

## Step 7.5: Update Pattern Signatures (Dentate Gyrus Learning)

After each reflection, update the pattern signature library.

```
Bash: pattern-signatures-read.sh --active --category {hypothesis.category}   # exit 1: read failed, skip Step 7.5
# No match, [] included: before step 2 scan --summary for a related category's (exit 1: no step 2); read it by --id.

1. MATCH CHECK: Does this resolved hypothesis match an existing signature?
   Compare conditions from the ABC chain against each signature's conditions

   If MATCH found:
     Record outcome via script:
       bash core/scripts/pattern-signatures-record-outcome.sh {sig-id} CONFIRMED   # or CORRECTED

     If outcome was surprising (surprise >= 7):
       Extract what made this case different
       Add new separation_marker to the signature
       Log: "DG LEARNING: {signature.name} — new separation marker: {marker}"

     If outcome contradicted signature's expected behavior:
       Decrease signature confidence by 0.05
       Add entry to confused_with if identifiable pattern

     Evaluate pattern signature status:
       hit_rate = outcome_stats.confirmed / outcome_stats.total
       If hit_rate < 0.30 AND outcome_stats.total >= 10: set status: contradicted

2. NEW PATTERN CHECK: Is this a new recognizable pattern?
   If the ABC chain reveals conditions NOT matching any signature:
     AND the same condition has occurred 2+ times (check violations.md for repeats):
       Create new signature entry via script:
         echo '<JSON>' | bash core/scripts/pattern-signatures-add.sh
         `id` and `created` are auto-set by the script — omit both; capture
         the assigned id from stdout's full record JSON. Fields to supply:
         name ({descriptive kebab-case name}), description, conditions
         ({from hypothesis_context}), expected_outcome, outcome_stats
         ({total: 1, confirmed: 0 or 1}), retrieval_cues ({from antecedents}),
         separation_markers ({what makes this different}), status ("active"),
         created_session ({current session_count from aspirations-read.sh --meta}).
       Log: "NEW PATTERN SIGNATURE: {name from stdout id} — discovered from {hypothesis-id}"

3. CONFUSION CHECK: Was a pattern wrongly matched during evaluation?
   If the hypothesis's evaluation record shows a pattern_match (not loaded: read it by --id)
   AND the outcome contradicts the matched signature's expected behavior:
     Add this case to confused_with for the matched signature:
       sig_id: {correct signature}
       name: {correct pattern name}
       distinguishing_feature: {what was different}
     Log: "PATTERN SEPARATION UPDATE: {matched} ≠ {actual} — {distinguishing feature}"
```

## Step 7.5b: Entity Extraction and Cross-Linking — RETIRED (g-115-2047)

**Skip this step; do not attempt an entity_index write.** Why it was retired:
`core/config/rationale/reflect-on-outcome.md` § "Step 7.5b".

## Step 7.6: (RETIRED — g-395-10)

Belief registry (beliefs.yaml / transitions.yaml) retired. No action needed.

## Step 7.6b: Contradiction Detection

1. Check `interference_with` field in any articles updated during this reflection
2. If interference detected:
   a. Read the interfering article
   b. Determine if this is a genuine contradiction or compatible knowledge
   c. If contradiction: update both articles to clarify relationship and log
      the contradiction in the reasoning bank or outcome ledger
   d. If compatible: update both articles to clarify relationship

## Step 7.6c: Process-Outcome Dual Classification

For each resolved hypothesis in this reflection batch, take the dual classification
from the script (outcome + original confidence; no step-attribution dependency). It
returns `earned_confirmed`, `lucky_confirmed`, `unlucky_corrected` or
`deserved_corrected` (the line is confidence 0.60) and `process_quality`:

    Bash: bash core/scripts/reflect-bookkeeping.sh dual-classification --outcome {OUTCOME} --confidence {confidence}

    # FLAT top-level fields — pipeline-update-field.sh REJECTS dotted paths
    # (dotted_field_rejected, observed live 2026-07-12 g-001-08), and
    # /review-hypotheses Step 4.1 already writes these FLAT at resolution
    # time. If the record already carries dual_classification +
    # process_quality (the normal case for records resolved via
    # /review-hypotheses), SKIP the script and these writes — do not invent
    # a second nested location for the same data.
    Bash: pipeline-update-field.sh {id} dual_classification {result.dual_classification}
    Bash: pipeline-update-field.sh {id} process_quality {result.process_quality}

## Step 7.7: Context Gap Analysis (Context Manifest Review)

If the hypothesis record has a `context_consulted` section, analyze whether the right context was loaded:

```
Read hypothesis.context_consulted (if exists — older hypotheses may not have this)

# Step A: List the context that EXISTED but was NOT consulted. The script reads
# the tree index and the active pattern signatures itself, so neither goes into
# context (do NOT world-cat _tree.yaml or read the signatures here).
Bash: reflect-bookkeeping.sh context-gap --hypothesis-category {category} \
        --consulted-nodes '<tree_nodes_read as JSON>' \
        --consulted-signatures '<pattern_signatures_checked as JSON>' \
        --outcome {CONFIRMED|CORRECTED}
If result.tree_index_read is false: the tree index could not be read, so a
  zero missed_tree_nodes is no evidence of full context. Say so in the log.

# Step B (judgment): the missed lists are candidates, matched by category the
# way retrieve.sh matches (missed_tree_node_channels says how). For each one you
# judge relevant, append to context_consulted.context_gaps_identified:
      - type: "missed_tree_node"     node_id: "{node}"
        relevance: "Would have provided {insight}"
      - type: "missed_pattern"       signature_id: "{sig-NNN}"
        relevance: "Pattern {name} would have flagged {issue}"
      - type: "missed_guardrail"     guardrail_id: "{guard-NNN}"
        relevance: "Rule {name} governed this claim's shape and was absent from the formation context"
# For a CORRECTED record also run one free-text retrieve on the claim's SHAPE (the script
# lists tree nodes and signatures only) and record a governing guardrail it returns as
# missed_guardrail, in this record's own context_consulted list (this Step B), not only the
# flat write of Step C.
# Rationale (WHY the manifest list and the blind spot): core/config/rationale/reflect-context-gap-lanes.md
Act on result.learning_signal and result.encoding_bonus as given, unless your
review dropped every candidate, which means no gaps (no bonus):
  gap_contributed_to_corrected → Log "CONTEXT GAP CONTRIBUTED TO CORRECTED
    HYPOTHESIS: {gap description}"; increase encoding_score by encoding_bonus
  full_context_correlated_confirmed → Log "Full context load correlated with
    confirmed hypothesis"

# Step C: Write gaps back to resolved record
Bash: pipeline-update-field.sh {hypothesis-id} context_gaps_identified '<JSON array>'
```

## Step 7.7d: Finalize Context Quality Rating (Retrieval Protocol Phase 5)

If the resolved record's `context_quality.usefulness` is `pending` or missing, rate it now with full reflection context:

```
Read hypothesis.context_consulted.context_quality

If usefulness is "pending" or missing:
    Rate using ABC chain and violation analysis:
      - CONFIRMED + context supported reasoning → "helpful"
      - CONFIRMED + context irrelevant to why we were right → "neutral"
      - CORRECTED + context contributed to the error → "misleading"
      - CORRECTED + context had no bearing → "irrelevant"
      - CONFIRMED + no context loaded → "neutral"
      - CORRECTED + no context loaded → "irrelevant"

    Identify most_valuable_source:
      Which loaded item's information appears in the ABC antecedents or behavior?
      Format: "{layer}:{id}" — or "none" if nothing was useful

    Identify least_valuable_source:
      Which loaded item added zero value to the reasoning chain?
      Format: "{layer}:{id}" — or "none" if all were useful

    Write chain_note: one-sentence linking context quality to outcome
    Update resolved record with finalized context_quality

If usefulness already rated (not "pending"):
    Only override if reflection reveals the rating was wrong
    If corrected: append " (corrected by /reflect)" to chain_note
```

## Step 7.7e: Strategy Usage Tracking

```
Read hypothesis context_consulted.deliberation (if exists, else skip)
ids = the extracted strategies it loaded AND marks ACTIVE (`strategies.sh list` maps a condition to its id)
IF ids: Bash: strategies.sh apply {ids joined by ,}   # times_applied += 1, last_applied = today; rc 1 names an unknown id
```

## Step 7.7f: Update Experiential Index + Utilization Scores

Runs after Step 7.7d so the context quality rating is always finalized before aggregation.

```
# Part 1: Experiential Index — one call, no hand edits. It rebuilds
# experiential-index.yaml from the pipeline, by_context_quality included
# (usefulness buckets, helpful_rate, source layers, context gaps), so it
# runs after Step 7.7d wrote context_quality. It prints one line.
Bash: experience-recompute-index.sh --summary

# Part 2: Utilization Score Updates (ReasoningBank tracking)
# You read the deliberation; the script works out every counter and runs every
# increment in ONE call (one wrapper call per id and field, chosen by the id's prefix).
Read hypothesis context_consulted.deliberation (if exists, else skip Part 2)
Build the deliberation JSON from it:
  loaded_items:          [{id: rb-NNN or guard-NNN, key: content key if you have it}, ...]
                         (every reasoning bank entry and guardrail that was loaded)
  active_ids:            ids the deliberation marks ACTIVE
  skipped_ids:           ids the deliberation marks SKIPPED
  most_valuable_source:  context_quality.most_valuable_source  (layer:id)
  least_valuable_source: context_quality.least_valuable_source (layer:id)
echo '<deliberation JSON>' | Bash: bash core/scripts/reflect-bookkeeping.sh utilization-delta --apply
# rc 0 = every increment applied; rc 3 = read "failed" and log each entry (advisory,
# go on). A spooled increment lands in the utilization sidecar at flush, so do NOT read
# the record back for its score: retirement candidates come from reflect-maintain and
# bulk-retire-dead-entries.py, which read counters through utilization_of().

# OWNER-SCOPED (g-115-5423): each record names the store it was loaded from.
# WHY + owner source: core/config/rationale/reflect-on-outcome.md (7.7f)
One call for every experience record consulted during this reflection cycle:
    echo '[{"id": "{exp-id}", "owner": "{owner}", "useful": true|false}, ...]' \
      | bash core/scripts/reflect-bookkeeping.sh experience-usefulness
    owner  = the agent whose store this record was loaded from (omit for $MIND_AGENT)
    useful = true if the experience informed the ABC chain or strategy extraction
    # Bumps are spooled and folded into each owner store by a rate-limited flush.
    # not_delivered, or a flush status of no_claim: advisory; log "not delivered",
    # go on (rb-101613)
```

## Step 8: Spark Check

After every reflection, ask:
1. Does this lesson change how we should discover opportunities? → Update discovery filters
2. Does this challenge an existing knowledge article? → Flag for re-research
3. Should we adjust category priorities? → Propose aspiration evolution
4. Is there a new trap type to watch for? → Add to `world/knowledge/patterns/traps.md`
5. Should a new aspiration be created? → Propose via gap analysis
6. Should confidence thresholds change for any category? → Propose calibration adjustment

**Q6: Capability Gap Detection** (feeds /forge-skill):
```
Did we hit a CAPABILITY GAP during this hypothesis cycle?
Gap detection heuristics:
  - "Did I perform a manual multi-step operation that could be a skill?"
  - "Did I need data that no existing skill provides?"
  - "Did I repeat the same procedure I've done before?"
  - "Did I use WebSearch as a workaround for something a structured skill would handle?"
  - "Did I hit a tool failure and have to improvise?"

If YES:
  Bash: echo '{"find":"<procedure name + steps>"}' | bash core/scripts/skill-gap-record.sh
  If gap already exists:
    Bash: echo '{"gap_id":"<gap-NNN>","encounter":{"date":"<YYYY-MM-DD>","goal_id":"<goal-id>","context":"<one line>"},"reason":"<goal-id>"}' | bash core/scripts/skill-gap-record.sh
  If gap is new:
    Bash: echo '{"procedure_name":"<name>","description":"<what it does>","estimated_value":"<low|medium|high>","type":"<utility|analytical>","encounter":{"date":"<YYYY-MM-DD>","goal_id":"<goal-id>","context":"<one line>"},"reason":"<goal-id>"}' | bash core/scripts/skill-gap-record.sh
      # `type` is REQUIRED (g-115-3131): it gates the forge developmental bar.
      # utility = mechanizes an ALREADY-DERIVED procedure -> CALIBRATE; analytical =
      # the OUTPUT needs domain-mature judgment -> EXPLOIT. Unsure -> `utility`.
  # skill-gap-record.sh is the one gap writer (spark, encode-session, forge-skill):
  # next id, the append or the two field sets, one retry, the read-back. On
  # verdict `unconfirmed` do NOT write again (guard-1578); on `failed` with
  # present_after_failure false, file an Investigate goal.

  # --- Forge criteria check: turn ready gaps into goals ---
  # GUARD: skip already-forged gaps (Phase 9.2 also checks this)
  IF gap.status == "forged": skip forge criteria check

  # Readiness gate shared with /forge-skill Step 1 (g-115-9042). Exit 0 = PASS/WAIVED.
  Bash: bash core/scripts/forge-gate-check.sh {gap.id}
  IF exit code == 0:

    # Check no forge goal exists for this gap (live store, not the bounded compact summary, g-115-6720)
    Bash: aspirations-query.sh --goal-field origin_signal "idea:forge-ready-{gap.id}" --goal-status pending,in-progress,blocked,candidate
    IF it returns a goal → skip

    Determine target_aspiration_id as sq-013 step 2: current aspiration if it accepts
      new goals → an active one with matching category → /create-aspiration from-self

    Build goal JSON:
      title: "Forge skill: {gap.procedure_name}"
      skill: "/forge-skill"
      args: "skill {gap.id}"
      priority: "MEDIUM"
      status: "pending"
      discovered_by: current hypothesis ID (if available)
      discovery_type: "capability_gap"
      origin_signal: "idea:forge-ready-{gap.id}"   # canonical: spark/evolve dedup on it
      verification:
        outcomes: ["Gap {gap.id} disposition recorded on the gap: forged, satisfied-by-extension or dismissed"]
        checks: []   # rationale/forge-ready-filer-outcome.md

    File via aspirations-add-goal.sh --source <target's source> {target_aspiration_id}
    Log: echo '{"date":"...","event":"forge-ready","details":"Gap {gap.id} met forge criteria (encountered {N}x), goal created in {asp-id}","trigger_reason":"reflect-q6-gap-detection"}' | bash core/scripts/evolution-log-append.sh
    Log in journal: "Forge-ready: gap {gap.id} → goal added to {asp-id}"
```

**Q7: Experiential Memory Index**: nothing to write. Step 7.7f Part 1's
`experience-recompute-index.sh` already rebuilt by_category, by_violation_cause
and by_context_quality from the pipeline. Do not edit experiential-index.yaml by
hand: the next recompute rewrites the whole file and drops any section it does
not derive.

**Q8: Skill Underperformance Detection** (feeds /forge-skill):
```
Did an existing skill UNDERPERFORM during this hypothesis cycle?
  - "Did a forged skill fail or produce wrong output?"
  - "Did I have to work around a skill's limitation?"
  - "Did a skill's procedure need manual correction?"

If YES:
  Log underperformance event in journal
  If 3+ underperformance events for same skill → create goal to retire/fix the skill
```

## Step 8.25: Knowledge Reconciliation Sweep

After extracting lessons from a hypothesis outcome, check whether the lesson
invalidates existing knowledge beyond the hypothesis record itself.

```
IF hypothesis was CORRECTED or had surprise >= 5 or encoding_score >= 0.6:
    For each node consulted during this hypothesis lifecycle (from context):
        Read node .md file
        Compare node content against lesson learned:
          - If lesson CONTRADICTS something the node states → update immediately
          - If lesson REFINES the node's understanding → append compressed insight
          - If no bearing → skip
        IF updated:
            Set last_update_trigger: {type: "post-reflection-reconciliation",
                source: hypothesis-id, session: N}
            Log: "KNOWLEDGE RECONCILIATION: {node_key} updated after {hypothesis-id}"
        IF update needed but too complex for inline fix:
            echo '<json>' | wm-append.sh knowledge_debt

# Post-reflection reconciliation extends to experience-informed nodes
Bash: experience-read.sh --most-retrieved 10
For each high-retrieval experience with tree_nodes_related:
    For each related tree node:
        IF node was last_updated BEFORE the reflection that just ran:
            Check if reflection insights should update this frequently-consulted node
            IF yes: update node, set last_update_trigger: {type: "post-reflection-reconciliation"}
            Log as HIGH priority knowledge debt if deferred
```

## Step 8.5: Tree Growth Trigger

Do not check growth here: `/reflect-tree-update` (Step 2, item 7) runs
`tree-growth-check.sh` on the node it writes, after counting the article.
If a new category was detected without a tree node:
```
bash core/scripts/category-resolve.sh --label "<category>"
IF answer is no-node or no-category: do what core/config/conventions/category-registry.md
  "The node a step works on" says (search by the finding, else knowledge debt)
```
Never hand-edit `_tree.yaml` (Edit is denied; no script writes `unmapped_categories`).

## Tree Update Protocol

When tree nodes are updated during this reflection, invoke `/reflect-tree-update` to propagate changes upward through the memory tree.
