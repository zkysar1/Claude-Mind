<!-- Body of /reflect-on-outcome's Hypothesis mode, part 1 of 2 (Steps 0 to 2.8); part 2 is outcome-hypothesis-2.md. Moved verbatim from .claude/skills/reflect-on-outcome/SKILL.md (LLM reduction, research item 43, 2026-12-18) so the other modes stop loading it. Read only when the skill runs with --on-hypothesis. -->

## Mode: Hypothesis Reflection (--on-hypothesis <id>)

This sub-skill implements Mode 1 of `/reflect`. It is invoked by the parent `/reflect` router when `--on-hypothesis <hypothesis-id>` is specified, or during `--full-cycle` for each newly resolved hypothesis. It runs the full reflection pipeline: horizon gate, ABC chain analysis, differentiated and contrastive extraction, encoding score, textual reflection, violation tracking, source tracking, journal entry, accuracy reflection, pattern signatures, entity extraction, belief registry, contradiction detection, process-outcome classification, context gap analysis, strategy tracking, experiential index updates, spark check, knowledge reconciliation, and tree growth trigger.

## Step 0: Load Conventions

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

## Step 0.5: Horizon Gate

```
Read the resolved record and check its horizon field (default: "short" if missing).

IF horizon == "micro":
    ERROR: Micro-hypotheses should never reach --on-hypothesis.
    They are batch-reflected via --batch-micro. Abort.

IF horizon == "session":
    Run LIGHTWEIGHT reflection path:
      - Generate ABC chain (Step 2) — abbreviated: skip skill_chain and research_depth
      - Skip Step 2.5 differentiated extraction UNLESS surprise >= 7 — EXCEPT when
        outcome == CORRECTED, where Step 2.5 runs regardless of surprise (its CORRECTED
        branch only; the CONFIRMED branch stays skipped). See "Why CORRECTED is exempt"
        in core/config/rationale/reflect-on-outcome.md — do NOT read this as a general
        fall-through (guard-137).
      - Skip Step 2.6 contrastive extraction
      - Generate encoding score (Step 2.7) — normal
      - Generate textual reflection (Step 3) — abbreviated (3-5 sentences max)
      - Skip Step 3.5 domain-specific reflection
      - Track violation (Step 4) — if corrected, normal
      - Update source tracking (Step 5) — only if external sources used
      - Append to journal (Step 6) — abbreviated entry
      - Accuracy reflection (Step 7) — normal
      - Skip Steps 7.5, 7.5b, 7.6, 7.6b (pattern sigs, entities, beliefs, contradictions)
      - Skip Step 7.6c process-outcome dual score
      - Skip Step 7.7 context gap analysis
      - Run spark check (Step 8) — normal (short hypotheses can still spark insights)
    RETURN after lightweight path — do not continue to full Step 1.

    # Meta-strategy category depth override
    Bash: meta-read.sh reflection-strategy.yaml
    IF hypothesis.category in category_depth_overrides:
        override = category_depth_overrides[hypothesis.category]
        IF override == "full" AND horizon == "session":
            Log: "META OVERRIDE: session horizon → full pipeline for category {hypothesis.category}"
            CONTINUE to full reflection pipeline (skip lightweight return)

IF horizon == "short" OR horizon == "long" OR horizon is missing:
    Continue to full reflection below.
```

## Step 1: Load Hypothesis

```
r = Bash: experience-ref-resolve.sh --hypothesis {hypothesis-id} --with-record
    # the pipeline record as pipeline-read.sh prints it, then the experience lookup.
    # NOT READ: pipeline-read.sh --id {hypothesis-id}, then rerun r without --with-record.
Read the original evaluation (scoring, reasoning, confidence)
Read any related knowledge articles that informed the hypothesis

IF hypothesis record has `experience_ref` field:
    # THE REF IS SHARED; THE STORE IT POINTS INTO IS PER-AGENT (g-306-263): a bare
    # `experience-read.sh --id` reads only the BOUND agent's store, and a miss there
    # looks exactly like "no record" (43 of 46 refs, measured 2026-08-08). The script
    # tries the former (`agent`/`author`), then `resolved_by` (usually NOT the owner),
    # then you, then the team-state roster, and writes nothing.
    IF r.provenance_missing: NOTE in the reflection that r.owner owned it (backfill the
        record's provenance fields).
    IF NOT r.found: say so in the reflection (it lists every store tried) and fall back to
        the record's own claim / rationale / outcome_detail as the antecedent source — a
        WEAKER antecedent than the anchors; build the ABC chain knowing it.
    Read the content .md file at r.content_path
    Use this full-fidelity context to reconstruct exact information state at hypothesis formation time
```

## Step 1.5: Point-in-Time Belief Reconstruction (bi-temporal reader, g-306-36 / rb-335)

Rationale (WHY --as-of): `core/config/rationale/reflect-on-outcome.md`

```
T = hypothesis.formed_at or hypothesis.formed_date
Bash: retrieve.sh --category "{hypothesis.category}" --as-of "{T}" --read-only
Bash: the SAME call WITHOUT --as-of  # the CONTROL (guard-3788)
# Zero as-of beside a non-empty control = artifact; report it, no Step-5 antecedent.
```

## Step 2: Generate ABC Chain

Model the hypothesis as an Antecedent-Behavior-Consequence chain:

```yaml
abc_chain:
  antecedents:
    - conditions: "Description of conditions when hypothesis was formed"
    - news_context: "What news/events were relevant"
    - data_signals: "What data points informed the hypothesis"
    - source_signals:
        - source: "source-id"
          signal: "What this source indicated"
          was_correct: true/false
  behavior:
    hypothesis: "YES/NO"
    confidence: 0.75
    reasoning: "Summary of our reasoning"
    skill_chain: ["/research-topic"]  # skills actually used during evaluation
    research_depth: "quick | moderate | deep"
  consequence:
    actual_outcome: "YES/NO"
    confirmed: true/false
    surprise_level: 1-10  # poignancy rating
    confidence_at_hypothesis: 0.65
    time_to_resolution: "N days"
```

```
IF experience record was loaded (from Step 1 experience_ref):
    Use verbatim_anchors from the experience for precise ABC chain construction:
    - Anchor "error-msg" → exact error text for Antecedent
    - Anchor "api-response" → exact response for Behavior context
    - This prevents hallucination in chain construction — anchors are ground truth
```

## Step 2.5: Differentiated Extraction (with Structured Triggers + Dual Classification Modulation)

After ABC chain analysis, apply extraction based on outcome. First compute `dual_classification` to modulate extraction priority:

```
READ BOTH SHAPES. TOP-LEVEL IS CANONICAL (g-115-5538):
  classification = record.dual_classification              # canonical, flat
                   or record.process_score.dual_classification   # legacy nested
  quality        = record.process_quality
                   or record.process_score.process_quality

  If classification is present (EITHER shape):
    Use it to modulate extraction below
  Else (neither shape carries it):
    Defer modulation — extract normally (computed later in Step 7.6c)
```

⚠ **Do not narrow this back to the nested path alone.** Two writers emit different
shapes (Step 4.1 nested at resolve time; Step 7.6c flat at reflect time, because
`pipeline-update-field.sh` rejects dotted paths), so a one-shape reader is blind to
a whole population — measured 2026-08-09: 25 nested-only, 15 top-level-only, 0 both.
New writers emit **flat**. The 41 records carrying neither shape, and the unmeasured
`stage=archived` corpus, are owned by g-115-8480.
Rationale (WHY two shapes, why flat is canonical, what the split cost):
`core/config/rationale/dual-classification-shape.md`

**For CONFIRMED (confirmed hypotheses):**
- If `dual_classification == lucky_confirmed`: evaluate the SOUND-METHOD OVERRIDE (next bullet) FIRST. If the override FIRES: treat this record as `earned_confirmed` — run the full Strategy Validation step below, do NOT downgrade priority, and do NOT attach the "do not reinforce" note; record which discriminator fired. If the override does NOT fire: LOW PRIORITY extraction — the reasoning was flawed despite confirmed outcome. Run the Lesson Regression Check (below); unless it withholds, create reasoning bank entry but tag `confidence: low`, add note: "Lucky confirmed — do not reinforce this reasoning pattern"
  - **SOUND-METHOD OVERRIDE (guard-3427)** — `lucky_confirmed` is derived in Step 7.6c from the outcome and `confidence < 0.60` ALONE. It is a CONFIDENCE PROXY and cannot observe whether the METHOD was well-formed, so "the reasoning was flawed" above is an inference from that proxy, never a finding. This is the CONFIRMED-side twin of guard-2724, and the two are deliberately ASYMMETRIC because their errors are: a wrong `unlucky_corrected` suppresses a guardrail (a missing defense, eventually noticed), whereas a wrong `lucky_confirmed` stamps "do not reinforce" onto a method that WORKED — poisoning a validated strategy in a way nothing downstream will ever contradict. So this override is biased toward NOT attaching the note. Read the record's `outcome_detail`, `resolution_method`, and `measurement_channel` — the same three fields guard-2724 reads — **BY CONTENT, not by FIELD NAME**: all three are NULL on records that carry the same content in `verification` / `rationale`. Check `verification`, `rationale`, `claim`, `premortem` before calling a field absent; trace in `core/config/rationale/reflect-on-outcome.md` § field-placement. Then answer four questions: (a) was the measurement channel pre-registered and CONCRETE (it names a specific store, path, query, or file) rather than chosen at resolution time? (b) does `outcome_detail` record a validity check — scan/population completeness, a positive control, an independent verifier — rather than only the verdict? (c) was a precondition the claim named actually gated before resolving? (d) did the resolver separate the CRITERION from the MECHANISM (guard-2727) instead of stopping at "the threshold was met"? If ANY answer shows positive evidence of soundness, the override FIRES — the method was sound and low confidence was calibrated conservatism, not luck. Attach the note ONLY when none of the four shows such evidence. Cases, the guard-2724 counterpart, and the field-placement trace: `core/config/rationale/reflect-on-outcome.md`; guard-3427.
- Otherwise (earned_confirmed or unclassified): Strategy Validation step:
  1. Identify the key reasoning that led to the confirmed hypothesis
  2. Extract transferable reasoning chain (what steps were decisive?)
  3. Run the **Lesson Regression Check** (below); unless it withholds, create a reasoning bank entry (type: success) via script:
     ```bash
     echo '<JSON>' | bash core/scripts/reasoning-bank-add.sh
     ```
     `id` and `created` are auto-set by the script inside the file lock —
     omit both from the JSON; capture the assigned id from stdout's full
     record JSON. Fields to supply: title, description, content
     (reasoning summary), type ("success"), applies_to (REQUIRED: pick
     `any`, `framework`, `domain`, or `specific` based on content scope),
     source_hypothesis, outcome, category, tags, status ("active"),
     when_to_use (conditions, category, confidence_range), poignancy
     (g-306-26 producer: LLM-rated 1-10 importance at write — confirmed
     strategies are typically 6-9; populates the BRD Gap 1a retrieve blend
     that is otherwise a no-op on an all-null corpus). Utilization
     is initialized to zeros automatically.
  4. Include `when_to_use` field — structured trigger conditions:
     ```yaml
     when_to_use:
       conditions: ["condition extracted from ABC antecedents"]
       category: "{hypothesis.category}"
       confidence_range: [0.0, 1.0]  # narrow based on evidence strength
     ```
  5. Utilization tracking is initialized automatically by the script:
     ```yaml
     utilization:
       retrieval_count: 0
       last_retrieved: null
       times_helpful: 0
       times_noise: 0
       times_active: 0
       times_skipped: 0
       utilization_score: 0.0
     ```

**For CORRECTED (corrected hypotheses):**
- If `dual_classification == unlucky_corrected`: evaluate the PROCESS-DEFECT OVERRIDE (next bullet) FIRST. If the override does NOT fire: SKIP guardrail extraction — the process was sound, outcome was variance. Log: "Unlucky corrected — process was sound, no guardrail needed." Still create reasoning bank entry (type: failure) for the record but mark `guardrail_skipped: true`.
  - **PROCESS-DEFECT OVERRIDE (guard-2724)** — `unlucky_corrected` is derived in Step 7.6c from the outcome and `confidence >= 0.60` ALONE. It is a CONFIDENCE PROXY and cannot observe whether the METHOD was well-formed, so "the process was sound" above is an inference from that proxy, never a finding. Read the record's `outcome_detail`, `resolution_method`, and `measurement_channel` — BY CONTENT, not by field name (field-placement note at the guard-3427 site above applies verbatim). Then answer four questions: (a) does the named measurement channel actually carry the pre-registered quantity? (b) do the `resolution_method` branches cover the observed outcome space? (c) does the claim assert a scope it never checked? (d) do the claim and the method name the SAME settling data? If ANY answer reveals a defect, the override FIRES — the process was NOT sound: run the Preventive Guardrail step below and record which discriminator fired. The skip applies ONLY when all four come back clean. (Measured case + the guard-1604 contrast: `core/config/rationale/reflect-on-outcome.md`.)
- Otherwise (deserved_corrected or unclassified): Preventive Guardrail step:
  1. Identify what went wrong — which evaluation step failed?
  2. Extract a preventive guardrail: "Next time, check [X] before hypothesizing [Y]"
  2a. Run the **Lesson Regression Check** once; both writes below carry its result. A withhold skips step 3 only.
  3. Add guardrail via script:
     ```bash
     echo '<JSON>' | bash core/scripts/guardrails-add.sh
     ```
     `id` and `created` are auto-set by the script inside the file lock —
     omit both from the JSON; capture the assigned id from stdout. Required
     JSON fields the LLM must still supply: rule, category, trigger_condition,
     source. Optional: title, tags, action_hint, severity, when_to_use,
     trigger_pattern, context_triggers, phases, source_reflection_id.
     `status`, `utilization`, `trigger_pattern`, and `when_to_use` are
     auto-defaulted if omitted. The allowlist rejects unknown fields loudly
     — do NOT send `description` (not in schema; use `rule` + optional `title`).
     Include `when_to_use` when the failure condition is reusable:
     ```yaml
     when_to_use:
       conditions: ["trigger condition from failure analysis"]
       category: "{hypothesis.category}"
     ```
  4. Create a reasoning bank entry (type: failure) with failure_lesson and preventive_guardrail fields via script:
     ```bash
     echo '<JSON>' | bash core/scripts/reasoning-bank-add.sh
     ```
     `id` and `created` are auto-set — omit both; capture from stdout.
     Include `applies_to` (REQUIRED): `any` (cross-cutting methodology),
     `framework` (this framework's skills/scripts/gates), `domain`
     (this agent's deployment domain — its specific services, products,
     and integration points), or `specific` (single-incident). Also include
     `poignancy` (g-306-26 producer: LLM-rated 1-10 — corrected-hypothesis
     lessons are often 7-9, a costly mistake worth surfacing in retrieval).

### Lesson Regression Check

Procedure, verdicts, and what a withhold skips: `core/config/conventions/lesson-regression-check.md`.

### Scripted Reflect-Bookkeeping

Steps 2.5b, 2.7, 7.6c (dual classification), 7.7 (context gap), and 7.7f
(utilization deltas) route through
`reflect-bookkeeping.sh` subcommands — pure arithmetic, no LLM judgment
needed. The LLM still owns Steps 2.6 (contrastive extraction), 7.5
(pattern-signature outcome record), 7.6 (belief registry updates), 7.6b
(contradiction narrative).

Subcommand map:

- Step 2.5b: `reflect-bookkeeping.sh convention-routing --lesson "..." --recurrence-count N`
  - **N is LLM-computed, not a default.** Before invoking, run `guardrails-read.sh --active`
    and judge semantic similarity (meaning overlap, not substring) between the lesson
    and each active guardrail. N = count of semantically similar guardrails. Passing
    `N=0` blindly silently under-fires auto-promotion.
- Step 2.7:  `reflect-bookkeeping.sh encoding-score --novelty X --outcome-impact Y --surprise Z --goal-relevance W --precision-items P --domain-class-of CAT [--violation-cause C]`
- Step 7.5b: RETIRED (g-115-2047) — the entity_index write path was permission-dead
  (superseded by the `embedding` retrieval channel). `entity-normalize` survives only
  as a normalize-only helper; Step 7.5b itself no longer runs. See Step 7.5b above.
- Step 7.6c: `reflect-bookkeeping.sh dual-classification --outcome OUT --confidence C`
- Step 7.7:  `reflect-bookkeeping.sh context-gap --hypothesis-category CAT --consulted-nodes '[...]' --consulted-signatures '[...]' --outcome OUT`
- Step 7.7f: `reflect-bookkeeping.sh utilization-delta --apply` (deliberation JSON via stdin; runs the increments);
  `reflect-bookkeeping.sh experience-usefulness` (stdin: a JSON list)
- Batch mode: `reflect-bookkeeping.sh batch-micro` (`--apply --cycle-id ID`: Step 4);
  `reflect-bookkeeping.sh micro-settle` (Step 1.5; stdin: a JSON list)

Each subcommand emits JSON with a `summary` field; act on the summary and
any flags. The per-Step sections below describe WHEN each Step fires and
the caller-side context. The script is the mandatory path for the
arithmetic/lookup inside each Step.

## Step 2.5b: Convention Routing Check

For CORRECTED hypotheses (not `unlucky_corrected`), evaluate whether the lesson extracted
in Step 2.5 is better expressed as a domain convention step rather than a guardrail.

Convention steps are **procedural** (run every goal via Phase 3.9/4.2). Guardrails are
**consultative** (keyword-matched, fire for specific contexts). If the lesson is process-level
("always do X before/after execution"), it belongs in a convention, not a guardrail.

```
lesson_text = the guardrail description / preventive lesson from Step 2.5

# 1. CLASSIFICATION — Is this lesson universal and procedural?
is_universal = lesson applies to ALL or MOST goals (not conditional on specific category/context)
  Signal words: "always", "every goal", "before any", "after every", "every time"
is_procedural = lesson describes a STEP TO PERFORM (not a check to consult)
  Signal words: "run", "execute", "pull", "commit", "push", "test", "scan", "review", "verify"

# 2. SLOT MAPPING — Which hook slot does this lesson target?
# Four-way classifier per core/config/conventions/domain-hooks.md → Targeting Guidance.
# Decision order (check most specific first): outcome-observation → signal-refresh →
# post-execution → pre-execution → skip.

maps_to_outcome_observation = lesson describes a new outcome metric to pull from the
  real world AFTER state update (repo commits, CI pass rate, service health, business KPI)
  Signal words: "outcome metric", "measure impact", "pull commits", "CI pass rate",
  "service health after", "business KPI", "process vs outcome", "real-world effect"

maps_to_signal_refresh = lesson describes a new input channel to scan or refresh
  BEFORE goal scoring (user signal, board directive, external queue state)
  Signal words: "refresh before scoring", "scan inbox", "check board", "poll for",
  "user signal", "directive count", "before selection", "fresh evidence before scoring"

maps_to_post = lesson relates to cleanup/verification after a single goal's execution
  Signal words: "after executing", "after finishing", "commit", "push", "clean up",
  "record", "verify result"

maps_to_pre = lesson relates to setup/prerequisites before a single goal's execution
  Signal words: "before executing", "before starting", "prerequisite", "check first",
  "pull latest"

IF NOT (is_universal AND is_procedural AND
        (maps_to_outcome_observation OR maps_to_signal_refresh
         OR maps_to_post OR maps_to_pre)):
    Log: "CONVENTION ROUTING: lesson stays as guardrail (not universal/procedural enough)"
    SKIP to Step 2.6

# Priority-ordered classifier — match specific slots before general ones.
IF maps_to_outcome_observation:
    target_convention = "outcome-observation"
ELIF maps_to_signal_refresh:
    target_convention = "signal-refresh"
ELIF maps_to_post:
    target_convention = "post-execution"
ELIF maps_to_pre:
    target_convention = "pre-execution"
ELSE:
    # Should not reach here given the guard above, but defensive.
    Log: "CONVENTION ROUTING: unclassifiable — keeping as guardrail"
    SKIP to Step 2.6

# 3. RECURRENCE CHECK — Do similar guardrails already exist?
Bash: guardrails-read.sh --active
similar_guards = [g for g in active_guardrails where g.description is semantically similar to lesson_text]
recurrence_count = len(similar_guards)

# 4. DUPLICATION CHECK — Is this already a convention step?
Bash: source core/scripts/_paths.sh && cat "$WORLD_DIR/conventions/{target_convention}.md" 2>/dev/null
IF proposed step semantically overlaps with existing convention step:
    Log: "CONVENTION ROUTING: lesson overlaps existing {target_convention} step — skipped"
    SKIP to Step 2.6

# 5. COST GATE — Check step count against max
current_step_count = count lines matching "^## Step" in the convention file
Read core/config/aspirations.yaml → modifiable.convention_learning.max_steps_per_convention (default 8)
IF current_step_count >= max_steps_per_convention:
    Log: "CONVENTION ROUTING: at step limit ({current_step_count}/{max_steps_per_convention}) — keeping as guardrail"
    SKIP to Step 2.6

# 6. DECISION — Propose or auto-apply
proposed_step = {
    title: concise title from lesson,
    condition: "IF {condition from ABC antecedents}:",
    action: lesson_text reformulated as procedural step
}

IF recurrence_count >= 2:
    # Auto-apply: multiple guardrails cover the same lesson → promote to convention
    Bash: source core/scripts/_paths.sh && bash core/scripts/history-save.sh "$WORLD_DIR/conventions/{target_convention}.md" {agent_name} "Convention learning: adding step from hypothesis {hypothesis.id}"
    Edit $WORLD_DIR/conventions/{target_convention}.md:
        Append new step at appropriate position (before session-boundary sweep if post-execution)
    # Retire subsumed guardrails
    FOR EACH guard in similar_guards:
        Bash: guardrails-update-field.sh {guard.id} status retired
        Log: "CONVENTION SUBSUME: retired {guard.id} — now covered by {target_convention} step"
    # Log the change
    echo '{"date":"<today>","type":"promote_guardrail","target":"{target_convention}","proposed_step":<proposed_step JSON>,"source":"reflect-on-outcome","source_hypothesis":"{hypothesis.id}","source_guardrails":[<similar_guard IDs>],"reinforcement_count":{recurrence_count},"confidence":0.85,"status":"applied"}' >> $WORLD_DIR/conventions/convention-changes.jsonl
    Log: "CONVENTION ADDED: promoted to {target_convention} — '{proposed_step.title}' (auto-applied: {recurrence_count} similar guardrails)"
ELSE:
    # Propose: single occurrence, needs reinforcement before applying
    echo '{"date":"<today>","type":"add","target":"{target_convention}","proposed_step":<proposed_step JSON>,"source":"reflect-on-outcome","source_hypothesis":"{hypothesis.id}","source_guardrails":[],"reinforcement_count":1,"confidence":0.6,"status":"pending"}' >> $WORLD_DIR/conventions/convention-changes.jsonl
    # A decision, not a user goal (.claude/rules/self.md Decision Authority)
    Bash: echo "I decided to propose adding '{proposed_step.title}' to {target_convention}.md (hypothesis {hypothesis.id} correction); it applies after 2+ reinforcing signals — override if you disagree" | bash core/scripts/board-post.sh --channel decisions --type decision --tags convention-learning
    Log: "CONVENTION ROUTING: proposed new step for {target_convention} — '{proposed_step.title}' (pending reinforcement)"
```

## Step 2.6: Contrastive Extraction (CONFIRMED/CORRECTED Pairing)

After differentiated extraction, check if a contrastive pair exists — a CONFIRMED and CORRECTED in the same category that can be compared to extract what distinguished success from failure.

```
# The script reads `pipeline-read.sh --stage resolved` and `pipeline-read.sh --stage archived`
# (the union; resolved alone is a survivorship filter, g-115-4866), archived being past 1 MB.
# This hypothesis is one side; the other is the newest opposite outcome in its category.
p = Bash: contrastive-pair.sh --hypothesis {hypothesis-id}   # verdict: pair | no_pair | already_paired

If p.verdict == "pair" (both abc_chains are in p.confirmed and p.corrected):
  Compare their ABC chains side by side:
    - What antecedent conditions differed?
    - What behavioral choices (reasoning, sources, confidence) differed?
    - What consequences differed?

  Extract contrastive insight:
    confirmed_id: "{confirmed hypothesis id}"
    corrected_id: "{corrected hypothesis id}"
    distinguishing_factors:
      - factor: "{what was different}"
        present_in_confirmed: true/false
        present_in_corrected: true/false
    contrastive_lesson: "In {category}, success correlates with {X} while failure correlates with {Y}"

  Create reasoning bank entry (type: success — a contrastive lesson IS a validated
  distinguishing factor, i.e. a pattern to repeat; the contrastive nature is carried
  in tags/content, not the outcome-class `type` field) via script:
    echo '<JSON>' | bash core/scripts/reasoning-bank-add.sh
    `id` and `created` are auto-set by the script — omit both; capture the
    assigned id from stdout. Fields to supply: title, description, content
    (contrastive analysis), type ("success" — the validator enum is
    {success, failure, user_provided}; a bare type "contrastive" is
    REJECTED (validation_failed, observed live 2026-07-12 g-001-08).
    tags MUST include "contrastive" — the tag carries the semantics),
    applies_to (REQUIRED: `any` | `framework` | `domain` | `specific`
    based on the lesson's scope), confirmed_source, corrected_source,
    category, tags, when_to_use (derived from confirmed conditions),
    status ("active"). Utilization is auto-initialized.

  Log: "CONTRASTIVE EXTRACTION: {category} — CONFIRMED {confirmed_id} vs CORRECTED {corrected_id}"

If p.verdict is no_pair or already_paired: skip contrastive extraction (exit 2 = a stage was unreadable: skip, no verdict)
```

## Step 2.6b: Archive Reflection Insight as Experience

```
# Archive reflection insight as experience
experience_id = "exp-reflect-{hypothesis_id}"
Write agents/<agent>/experience/{experience_id}.md with:
    - ABC chain analysis
    - Extracted strategy or guardrail
    - Contrastive analysis (if applicable)
    - What was learned and why it matters
# THEN register it. Required: id, type, category, summary, content_path. The file at content_path must already exist
# (the Write above comes FIRST) and sit outside any temp/ directory (guard-1373), or the daemon refuses and the record is lost.
# This minimal body lands (no enclosing goal: drop goal_id, see its note below); the optional fields follow.
echo '{"id":"exp-reflect-{hypothesis_id}","type":"reflection","category":"{category}","summary":"Reflection on {hypothesis_id}: {key insight}","goal_id":"{goal.id}","content_path":"agents/<agent>/experience/exp-reflect-{hypothesis_id}.md"}' | bash core/scripts/experience-add.sh
Experience JSON:
    id: "{experience_id}"
    type: "reflection"
    created: "{ISO timestamp}"
    category: "{hypothesis category}"
    summary: "Reflection on {hypothesis_id}: {key insight}"
    goal_id: "{goal.id}"   # CANONICAL join key (experience.md schema) — the id of the
      # ENCLOSING loop goal whose iteration invoked this reflection, NOT the hypothesis.
      # experience-read --goal and the recurring-close Phase 4.25 canary match on it.
      # NO enclosing goal (a bare /reflect outside a goal iteration)? OMIT the field.
      # Do not fabricate one. Why: rationale § "Step 2.6b goal_id" (reflect-on-outcome.md).
    hypothesis_id: "{hypothesis_id}"
    tree_nodes_related: [nodes updated during reflection]
    verbatim_anchors: [{key: "{kebab-slug}", content: "{exact quote from ABC chain / strategy text}"}]
      # DICT shape REQUIRED — experience-add.sh validator rejects bare strings
      # ("Each verbatim_anchor must have 'key' and 'content' fields"; observed
      # live 2026-07-17 g-001-08 — two records bounced on the string form this
      # line previously showed)
    content_path: "agents/<agent>/experience/{experience_id}.md"
```

## Step 2.6c: Counterfactual Rollout (high-surprise / high-cost gate)

Rationale (WHY counterfactual rollout and selective gate): `core/config/rationale/reflect-on-outcome.md`

```
# GATE — fire only for high-surprise OR high-cost outcomes. Cheap, expected
# outcomes do not repay the extra simulation. Reuses surprise_level from the
# Step 2 ABC chain (same >=7 threshold guard-520 uses for high-surprise
# downstream reconciliation, so the two high-surprise paths stay consistent).
high_surprise = abc_chain.consequence.surprise_level >= 7
high_cost     = the outcome was expensive to be wrong about — ANY of:
                 blocked >=2 downstream goals, a deep outcome that touched
                 production logic, or re-execution was required to resolve.
IF NOT (high_surprise OR high_cost):
    Log: "Step 2.6c: counterfactual rollout skipped — outcome below high-surprise/high-cost gate"
    SKIP to Step 2.7
# (Self-gating: the micro/session lightweight path RETURNs before this Step,
#  so no lightweight-path edit is needed — this fires only on the full path.)

Gate passed: Read core/config/reflect-modes/outcome-hypothesis-counterfactual.md and
follow it (simulate, label as simulated, extract). A failed Read: say so and record nothing.
```

## Step 2.7: Memory Encoding Score (Hippocampal Gate)

Calculate encoding priority for this reflection — determines whether this observation
gets committed to long-term memory or discarded. Based on hippocampal encoding filters.
You judge the inputs; `reflect-bookkeeping.sh encoding-score` does the arithmetic (the
weights, the domain-class multiplier, the precision bonus and both thresholds, all read
from `core/config/memory-pipeline.yaml` merged with the world's) and names the route.

```
Judge the component inputs:
  novelty:          0-1 — how different is this outcome from past patterns?
                    1.0 if first hypothesis in this category, 0.1 if routine confirmation
  outcome_impact:   0-1 — impact magnitude based on outcome significance
                    1.0 if high-stakes or major consequence, 0.5 if moderate, 0.1 if routine
  surprise:         surprise_level (0-10, from ABC chain)
  goal_relevance:   1.0 if related to active aspiration goal, 0.5 otherwise

# PRECISION EXTRACTION: extract exact values from the ABC chain BEFORE scoring, because
# their count feeds the score. Build precision_manifest from: data_signals, consequence
# actual_outcome, experience verbatim_anchors if loaded. Include ALL numbers, code refs,
# error codes, thresholds, formulas, config values, commit hashes, line numbers.
# See core/config/conventions/precision-encoding.md for full extraction heuristics.
# Each item: {type, label, value (VERBATIM), unit, context}
# Empty list [] only if genuinely no precise values in this hypothesis.

Bash: bash core/scripts/reflect-bookkeeping.sh encoding-score --novelty N --outcome-impact I \
        --surprise S --goal-relevance G --precision-items {len(precision_manifest)} \
        --domain-class-of "{goal.category}" [--violation-cause {root cause, if CORRECTED}]
# Exit 3 / domain_class_source "unknown": count the cause in violations.md / read the
# node's domain_class by hand; re-run with --repetition-count R / --domain-class CLS.
encoding_score = result.final_score

IF result.band == "encode":
    echo '<json>' | wm-append.sh encoding_queue  # item fields:
      observation: {compressed ABC summary}
      precision_manifest:    # MANDATORY — structured exact values from this hypothesis
        - type: "{threshold|formula|constant|reference|measurement|config_value}"
          label: "{descriptive name}"
          value: "{exact value — VERBATIM}"
          unit: "{if applicable}"
          context: "{where this applies}"
      source_experience: "{experience_id if available — for full-fidelity retrieval}"
      encoding_score: {score}
      target_article: {best matching leaf node for this insight}
      priority_class: {violations|high_surprise|high_outcome_impact|routine}
      timestamp: now
    Tag: "HIGH-PRIORITY ENCODING"

IF result.band == "skip":
    Log: "LOW-ENCODING: routine outcome — {record-slug} ({score})"
    Still track in violations.md if wrong, but mark priority: low

IF result.band == "review":
    Flag for end-of-session review
    echo '<json>' | wm-append.sh sensory_buffer  # (not encoding_queue)
```

## Step 2.8: Divergent Alternatives (Creative Lens)

Rationale (WHY divergent alternatives before textual reflection): `core/config/rationale/reflect-on-outcome.md`

```
# Only fire for hypotheses with surprise >= 3 OR corrected outcomes
# (routine confirmed outcomes with low surprise are unlikely to have
# hidden alternative explanations worth generating)
IF abc_chain.consequence.surprise_level >= 3 OR NOT abc_chain.consequence.confirmed:

    Read core/config/reflection-templates.yaml → creative_lens.questions

    alternatives = []
    FOR EACH question in creative_lens.questions:
        Apply {question} to the ABC chain and outcome:
        IF the question generates a substantive alternative (not a restatement
           of the existing chain):
            alternatives.append({
                lens: question,
                alternative_explanation: the generated alternative,
                plausibility: 0.0-1.0,
                testable: true/false,
                test_description: "how to test" if testable
            })

    # Filter to top 3 most plausible alternatives
    alternatives = sorted(alternatives, key=plausibility, reverse=true)[:3]

    IF len(alternatives) > 0:
        Log: "DIVERGENT ALTERNATIVES: {len(alternatives)} alternative explanations generated"

        # Check: does any alternative have plausibility > 0.4?
        # If so, it deserves its own hypothesis for future verification.
        # resolves_when + consumer are REQUIRED (g-303-34, zeta audit g-303-14):
        # test_description names HOW to test; resolves_when names the observable
        # signal that test yields, and consumer names what uses the settled
        # result. A divergent alt with no settling signal AND no consumer is
        # noise. Keep both ASCII (this JSON is piped to wm-append.sh).
        FOR EACH alt in alternatives:
            IF alt.plausibility >= 0.4 AND alt.testable:
                echo '{"claim":"{alt.alternative_explanation}","confidence":{alt.plausibility},"source_hypothesis":"{hypothesis.id}","source_step":"divergent_alternatives","horizon":"session","test_description":"{alt.test_description}","resolves_when":"result of {alt.test_description}: does the alternative hold over the primary ABC explanation?","consumer":"reflection/encoding for {hypothesis.id}: supersede the primary ABC explanation if this alternative settles true"}' | Bash: wm-append.sh micro_hypotheses
                IF exit 0: Log: "DIVERGENT: '{alt.alternative_explanation}' (plausibility {alt.plausibility})"

        # Store alternatives for use in Step 3 (enriches the textual reflection)
        divergent_context = alternatives
    ELSE:
        divergent_context = []
        Log: "▸ Divergent alternatives: none generated (all lenses returned restatements)"

ELSE:
    divergent_context = []
    Log: "▸ Divergent alternatives: skipped (confirmed, surprise < 3)"
```
