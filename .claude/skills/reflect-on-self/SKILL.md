---
name: reflect-on-self
description: "Runs deep self-model reflection: synthesizes patterns across recent outcomes, extracts strategies into the archive, updates the Level 2 self-model, and calibrates confidence scores. Use whenever the loop hits the self-reflection cadence, sq-012 fires (\"does this outcome change my core purpose?\"), cumulative learning warrants rewriting self.md, or /reflect dispatches with --extract-patterns / --calibration-check. Produces self-model updates, not outcome-level insights."
user-invocable: false
parent-skill: reflect
triggers:
  - "/reflect-on-self"
  - "/reflect --extract-patterns"
  - "/reflect --calibration-check"
conventions: [pipeline, tree-retrieval, reasoning-guardrails, pattern-signatures]
minimum_mode: autonomous
companion_scripts: [core/scripts/reflect-self-stats.sh]
revision_id: "skill-bootstrap-reflect-on-self-3b9f63"
previous_revision_id: null
---

# /reflect-on-self — Self-Model Reflection

This sub-skill implements self-model reflection modes for `/reflect`. It is invoked
by the parent router for two modes:

- **Patterns mode** (`--extract-patterns`): Mine resolved hypotheses for strategies, synthesize Level 1 patterns, build Level 2 strategic self-model
- **Calibration mode** (`--calibration-check`): Analyze confidence calibration across all hypotheses

Each mode section below is self-contained with its own step numbering.

---

## Mode: Extract Patterns (--extract-patterns)

This sub-skill implements Mode 2 of `/reflect`. It is invoked by the parent `/reflect` router when `--extract-patterns` is specified, or during `--full-cycle` after individual hypothesis reflections complete. It mines the full resolved population — `--stage resolved` AND `--stage archived`, per Step 1 — for reusable strategies, synthesizes Level 1 patterns and Level 2 strategic self-models, and updates the knowledge base.

## Step 0: Load Conventions

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

## Step 1: Load the Full Resolved Population (resolved AND archived)

```
# The grouping and counting are a script; naming the patterns is yours.
Bash: reflect-self-stats.sh patterns
# It reads the UNION of BOTH stages (archive copy wins, as the meta does):
#   pipeline-read.sh --stage resolved
#   pipeline-read.sh --stage archived
# BOTH are REQUIRED: `--stage resolved` alone is a SURVIVORSHIP FILTER (9.4% of
# the store when measured), which hides real 3+ patterns and lets a small
# recent cluster read as one (g-115-4866). Do not read either stage yourself:
# `archived` alone is ~9 MB. Rates count CONFIRMED and CORRECTED only;
# `outcomes` counts every record, EXPIRED and UNRESOLVABLE included.
# CROSS-CHECK: overall accuracy and the horizon, depth, type and confidence-band
# buckets must match `pipeline-read.sh --meta`. A disagreement exits 1: your
# population is wrong, so synthesize nothing until it reconciles.
# JSON: `candidates` (buckets of n >= --min-n, default 3, at least 10 points
# from overall accuracy), `axes` (six, each with `present` n/N), `twins`.
Read all Level 0 reflections from journal entries
Read existing pattern files from $WORLD_DIR/knowledge/patterns/
```

## Step 2: Level 1 Reflection — Pattern Synthesis

When 3+ Level 0 reflections exist, write one block per `candidates[]` entry that
is a real pattern (`frequency` and `synthesized_from` come from it):

```yaml
level_1_reflection:
  level: 1
  date: "YYYY-MM-DD"
  synthesized_from: [list of hypothesis IDs]
  pattern: "Description of recurring pattern"
  frequency: N  # how many hypotheses fit this pattern
  conditions: "When does this pattern appear?"
  confidence: 0.0-1.0  # grows with more evidence
  action_recommendation: "What should we do when we see this pattern?"
  category: "politics/crypto/..."
```

A candidate is a lead, not a pattern: judge whether it holds (one goal's
cluster, a confound, a dead field), and add patterns the six axes cannot see.

## Step 3: Strategy Extraction

Mine high-accuracy hypotheses for reusable strategies. Record each one with one call:

```
echo '{"title": "...", "condition": "When we see [specific conditions]",
       "action": "Apply [specific skill chain / research approach]",
       "expected_outcome": "We tend to hypothesize correctly when...",
       "success_rate": 0.72, "sample_size": 7, "confidence": 0.6}' | Bash: strategies.sh add
# The script numbers it, sets first_observed/last_reinforced (default today),
# status active, times_applied 0, last_applied null, and appends it to
# extracted-strategies.md under the store lock. rc 1 "duplicate" names the
# strategy that already has this condition: run `strategies.sh reinforce <id>`
# and skip the tree compile below.

     # ── Compile strategy into tree node (wiki integration) ────────
     # Strategies in flat files are rarely consulted. The tree is the wiki.
     # Write the strategy as a Decision Rule in the relevant tree node.
     found = bash core/scripts/category-resolve.sh --label "{strategy condition category}"
     IF found.answer == "node":   # else the strategy stays in the flat file: never text-match the label
         strategy_node = {key: found.tree_node, file: found.file}
         Read strategy_node.file
         # Append to "## Decision Rules" section (create if missing):
         #   - IF {strategy.condition} THEN {strategy.action} — source: pattern-extraction, confidence: {strategy.confidence}, sample: {strategy.sample_size}
         Edit strategy_node.file with new decision rule
         # T21 PostToolUse hook (`tree-front-matter-sync.py`) auto-bumps
         # last_updated on every tree-node Edit — no explicit
         # `tree-update.sh --set last_updated` call needed (guard-531).
         Log: "▸ Strategy compiled to tree: {strategy_node.key}"
     # ── End tree compilation ──────────────────────────────────────
```

### Enabling Strategy Detection (MR-Search Temporal Credit)

In addition to direct success strategies, mine for **enabling strategies** — approaches
that often precede later success even when their own immediate outcome was weak.

```
# One read of the goal_execution experiences; prints only the records with
# temporal_credit > 0.1 (credited by later work), highest first, plus their
# count, first/last dates, total credit and per-category split.
Bash: enabling-experiences.sh
enabling_experiences = the printed records

IF the report does not say "fewer than the minimum":   # 2 or more
    # Look for patterns across enabling experiences
    # What did they have in common? (approach, category, skill, timing)
    # These are fundamentally different from direct success strategies:
    # they represent FOUNDATION-LAYING work that pays off downstream.

    enabling_strategy = {
        condition: "When starting work in [category] with low capability_level",
        action: "Apply [enabling approach pattern]",
        expected_outcome: "Sets up context for later success (not immediate results)",
        success_rate: proportion of enabling experiences that led to downstream success,
        sample_size: the printed count; first_observed, last_reinforced,
        temporal_credit_total: as printed,
        confidence: 0.4,  # Lower initial confidence — enabling strategies are harder to verify
        strategy_type: "enabling",  # Distinct from "direct" success strategies
    }
    echo '<enabling_strategy as JSON>' | Bash: strategies.sh add   # as above

    # ── Compile enabling strategy into tree node (wiki integration) ────────
    found = bash core/scripts/category-resolve.sh --label "{enabling_strategy condition category}"
    IF found.answer == "node":   # else the strategy stays in the flat file: never text-match the label
        strategy_node = {key: found.tree_node, file: found.file}
        Read strategy_node.file
        # Append to "## Decision Rules" section (create if missing):
        #   - IF {enabling_strategy.condition} THEN {enabling_strategy.action} — source: pattern-extraction (enabling), confidence: {enabling_strategy.confidence}, sample: {enabling_strategy.sample_size}
        Edit strategy_node.file with new decision rule
        # T21 PostToolUse hook auto-bumps last_updated — no explicit
        # `tree-update.sh --set last_updated` call needed (guard-531).
        Log: "▸ Enabling strategy compiled to tree: {strategy_node.key}"
    # ── End tree compilation ──────────────────────────────────────

    Output: "▸ Enabling strategy extracted from {printed count} temporal credit patterns"
```

## Step 3.5: Trajectory-Level Pattern Extraction (AVO-inspired)

When 3+ aspirations have 5+ completed goals each, extract trajectory-level patterns
across aspirations. Inspired by NVIDIA AVO (arXiv:2603.24517) — reasoning about the
SHAPE of progress over time, not just individual outcomes.

```
Bash: load-aspirations-compact.sh → IF path returned: Read it
mature_aspirations = [asp for asp in active where completed_goals >= 5]

IF len(mature_aspirations) >= 3:
    # One call loads shared data once; --with-shapes adds the script's shape grouping
    mature_asp_ids = [asp.id for asp in mature_aspirations]
    Bash: aspiration-trajectory.sh --with-shapes {mature_asp_ids joined by space}
    out = parse JSON output   # {trajectories: {asp-id: trajectory}, shapes}
    trajectories = [out.trajectories[aid] for aid in mature_asp_ids]

    # Cross-trajectory pattern mining:
    # 1. Velocity: which categories/scopes (sprint/project/initiative) sustain
    #    the highest learning velocity?
    # 2. Inflection points: what do high-learning goals share (research? audit?
    #    first contact with new code?) Clustered early (exploration) or spread?
    # 3. Plateaus: do aspirations plateau at similar completion fractions?
    # 4. Shape: each trajectory's `trajectory_shape` (front-loaded, back-loaded,
    #    uniform, spike-and-plateau, no-learning; null under 4 settled goals) and
    #    out.shapes {by_shape, best_shape, sample_size} come from the script.
    #    Do not reclassify by eye. best_shape is null under 2 learning shapes.

    trajectory_patterns = extract_cross_trajectory_patterns(trajectories)  # 1-3
    trajectory_patterns.best_shape = out.shapes.best_shape

    IF trajectory_patterns:
        Write to trajectory-patterns.md (resolve path via world-cat.sh first):
            YAML front matter + pattern descriptions
        Output: "▸ Trajectory patterns extracted from {len(trajectories)} aspiration arcs"

        # Feed into strategy extraction: if a trajectory shape predicts
        # higher total learning, recommend that shape in goal planning
        IF trajectory_patterns.best_shape:
            enabling_trajectory_strategy = {
                condition: "When planning goals for a new aspiration",
                action: "Structure goal sequence to produce {best_shape} trajectory",
                expected_outcome: "Higher total learning yield based on {out.shapes.sample_size} prior aspirations",
                strategy_type: "trajectory",
                confidence: 0.35,  # Low initial — trajectory patterns need more data
            }
            echo '<enabling_trajectory_strategy as JSON>' | Bash: strategies.sh add   # as above

            # ── Compile trajectory strategy into tree node (wiki integration) ────────
            strategy_node = bash core/scripts/tree-find-node.sh --text "{enabling_trajectory_strategy condition}" --leaf-only --top 1
            IF strategy_node found AND strategy_node.score > 0.3:
                Read strategy_node.file
                # Append to "## Decision Rules" section (create if missing):
                #   - IF {enabling_trajectory_strategy.condition} THEN {enabling_trajectory_strategy.action} — source: pattern-extraction (trajectory), confidence: {enabling_trajectory_strategy.confidence}
                Edit strategy_node.file with new decision rule
                # T21 PostToolUse hook auto-bumps last_updated — no explicit
                # `tree-update.sh --set last_updated` call needed (guard-531).
                Log: "▸ Trajectory strategy compiled to tree: {strategy_node.key}"
            # ── End tree compilation ──────────────────────────────────────
```

## Step 4: Level 2 Reflection — Strategic Self-Model

When 5+ Level 1 reflections exist, synthesize a strategic self-assessment:

```
We are [good/moderate/poor] at hypothesizing about [categories].
Our confidence is [well-calibrated / overconfident / underconfident] at [ranges].
Our best hypothesis approach is [skill chain].
Our biggest weakness is [pattern].
We should [strategic recommendation].
```

Bash: meta-set.sh meta-knowledge/_index.yaml  # update self-model
Update aspirations meta via Bash: `aspirations-meta-update.sh --source agent <field> <value>`.

## Step 5: Meta-Strategy Synthesis *(metacognitive self-modification)*

Review extracted patterns and strategies for meta-level implications:

a. **Goal selection patterns**: Do accuracy patterns suggest weight changes?
   Example: "Same-category goal streaks improve accuracy by 15%" → increase
   context_coherence weight in meta/goal-selection-strategy.yaml.

b. **Reflection patterns**: Do some reflection modes consistently yield more?
   Bash: meta-read.sh reflection-strategy.yaml --field roi_history
   If a mode's ROI is consistently > 2x average → add trigger_override to run it more often.
   If a mode's ROI is consistently near 0 → add skip_condition.

c. **Encoding patterns**: Are certain types of insights retrieved more often?
   If violations encoded to tree nodes are retrieved 3x more → add priority rule
   to meta/encoding-strategy.yaml.

For each proposed change:
  Bash: curriculum-contract-check.sh --action allow_meta_edits
  IF permitted:
      Bash: meta-set.sh {file} {field} {new_value} --reason "{pattern evidence}"

## Step 5.3: Meta-Heuristic Usage Report

Surface which meta/*-strategy.yaml heuristics are actually being applied via
strategy-apply.sh (wired into execute-protocol-digest.md Step 4b). Without this
step, times_applied counters accumulate silently with no surfacing in /reflect
output — the consumer exists but the signal never reaches the reviewer.

Heuristics with times_applied==0 past a staleness window are retirement candidates,
analogous to reflect-maintain Step 1a for extracted-strategies.md.

```
# The counting is a script (it reads both files named in strategy-apply.py
# STRATEGY_FILES through meta-read.sh: goal-selection-strategy.yaml
# selection_heuristics and aspiration-generation-strategy.yaml
# generation_heuristics):
Bash: reflect-self-stats.sh heuristic-usage
# JSON: total, applied (times_applied > 0), top (top 3 by times_applied),
# retirement_candidates (zero applications, added > 30 days ago),
# undated_unused, mature (applied >= 5), lines, failures (exit 1 on a read failure).

Output: print each entry of `lines` (usage count, top-used, retirement candidates).
FOR EACH c in retirement_candidates:
    Log: "META-HEURISTIC UNUSED: {c.id} added {c.added} — review for retirement"

# Strategic reclassification (judgment, stays here): if a heuristic has high
# times_applied AND correlates with outcome quality (from Step 2/3 patterns),
# promote it to convention or reasoning bank.
FOR EACH h in mature:
    IF correlates_with_positive_outcome:
        Log: "META-HEURISTIC MATURE: {h.id} applied {h.times_applied}x — consider promoting to guardrail or reasoning bank"
```

## Step 6: Update Knowledge Base

- Write new patterns to `world/knowledge/patterns/` with proper YAML front matter
- Update `world/knowledge/patterns/_index.yaml`
- Update meta-memory in `meta/meta-knowledge/_index.yaml`

PLACEMENT CHECK (rules vs. conventions): If the extracted pattern or strategy
would be encoded into a `.claude/rules/*.md` or `core/config/conventions/*.md`
file (because the pattern is universal-behavioral or framework-structural),
verify the content stays domain-agnostic per `.claude/rules/domain-free-examples.md`.
Domain-specific patterns (named services, endpoints, branded workflows) belong
in `world/conventions/*.md` instead. See `core/config/conventions/learning-routing.md`
§ "Rules vs Conventions" for the decision tree.

## Tree Update Protocol

When tree nodes are updated during pattern extraction or strategy compilation (decision rules written to tree nodes in Steps 3/3.5), invoke `/reflect-tree-update` to propagate changes upward through the memory tree.

---

## Mode: Calibration (--calibration-check)

This sub-skill implements Mode 3 of `/reflect`. It is invoked by the parent `/reflect` router when `--calibration-check` is specified, or during `--full-cycle` when 10+ resolved hypotheses exist. It analyzes confidence calibration across all hypotheses, bins them by confidence level, computes actual accuracy per bin, recommends self-consistency checks, and updates calibration data.

## Step 0: Load Conventions

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

## Step 1: Bin Hypotheses by Confidence Level (resolved AND archived)

```
# The binning and the arithmetic are a script; the reading of them is yours.
Bash: reflect-self-stats.sh calibration
# It fetches BOTH stages and bins their UNION (archive copy wins, as the meta does):
#   pipeline-read.sh --stage resolved
#   pipeline-read.sh --stage archived
# BOTH are REQUIRED. `--stage resolved` alone is a SURVIVORSHIP FILTER:
# `resolved` is the small live holding area and records migrate to `archived`
# as they age, so most scoreable records sit in `archived` (g-115-5100; mirrors
# Extract Patterns Step 1, g-115-4866, and review-hypotheses Mode 3 Step 1,
# g-115-3594). Only CONFIRMED and CORRECTED are scoreable; EXPIRED and
# UNRESOLVABLE stay out of every bin and both terms of every rate.
#
# CROSS-CHECK: the script compares the bins' overall accuracy with
# `pipeline-read.sh --meta` accuracy.accuracy_pct. A disagreement over 0.1
# points exits 1 with both figures: YOUR population is wrong — do not report
# until they reconcile.
#
# JSON per bin (<50% as one band, as the stored confidence_calibration_bias key
# keeps it, with its 40-49% slice split out beside it as slice_40_49; then
# 50-59, 60-69, 70-79, 80-89, 90-100%): total, confirmed, expected_pct,
# actual_pct, calibration_error_pp, mean_stated_pct and the type axis
# (by_type). Overall: scoreable, with/without confidence, overall accuracy,
# mean stated against accuracy (bias = mean stated - accuracy, as a fraction;
# positive = overconfident), Brier score with reliability, resolution and skill
# score, and an accuracy table per category.
#
# A recency window, if you add one, is keyed on `formed_date`, not
# `outcome_date`: corrections resolve first, so an outcome-keyed window reads a
# falling formation rate as a calibration change. Pipeline records carry no
# `created` key (rb-12098).
```

## Step 2: Read Actual Accuracy Per Bin

The script computes, for each bin:
expected_accuracy = midpoint of the bin (75% for 70-79%); the open-ended <50% band
and its 40-49% slice have no midpoint, so they use the mean STATED confidence of
their records. actual_accuracy = confirmed / total in the bin. calibration_error =
abs(expected - actual). Read which bins are off, by how much and at what n, and
whether the type axis concentrates the error in one hypothesis type.

## Step 3: Multi-Sample Self-Consistency Check

For future hypotheses, recommend using self-consistency:
```
1. Generate 3-5 independent assessments of the same question
2. Measure agreement level
3. High agreement (4/5 or 5/5) = high confidence
4. Moderate agreement (3/5) = moderate confidence
5. Low agreement (2/5 or less) = low confidence or skip
Bash: echo "reflect-on-self phase documented"
```

## Step 4: Update Calibration Data

Write calibration report to journal (from the Step 1 JSON: n, accuracy, mean stated, bias, the bins that are off) and update:
- Aspirations meta confidence_calibration_bias via Bash: `aspirations-meta-update.sh --source world -- confidence_calibration_bias <value>` (the `--` lets a negative value land, g-115-10411; read via `aspirations-read.sh --source world --meta`; write to world because the loop's unqualified `aspirations-read.sh --meta` calls default to the world meta, where this field already lives, so an agent-meta write lands in a file those calls never read, g-115-5100)
- `meta/meta-knowledge/_index.yaml` category-level calibration data

---

## Chaining Map (All Modes)

| Direction | Skill/Script | Modes | How |
|-----------|-------------|-------|-----|
| Called by | `/reflect --extract-patterns` | Patterns | Mode routing from parent |
| Called by | `/reflect --calibration-check` | Calibration | Mode routing from parent |
| Calls | `/reflect-tree-update` | Patterns | Propagate tree changes upward |
| Calls | `pipeline-read.sh` | Both | Load resolved hypotheses |
| Calls | `experience-read.sh` | Patterns | Temporal credit patterns |
| Calls | `aspiration-trajectory.sh` | Patterns | Trajectory-level mining |
| Calls | `tree-find-node.sh` | Patterns | Strategy → tree compilation |
| Calls | `curriculum-contract-check.sh` | Patterns | Gate meta-strategy edits |
| Calls | `meta-set.sh` | Patterns | Meta-strategy updates |
| Calls | `aspirations-meta-update.sh` | Both | Calibration data, self-model |
| Updates | `world/knowledge/patterns/` | Patterns | Pattern files |
| Updates | `world/knowledge/strategies/` | Patterns | Strategy files |
| Updates | `meta/meta-knowledge/` | Both | Self-model, calibration |
| Updates | Tree node Decision Rules | Patterns | Strategy compilation |
| Updates | `agents/<agent>/journal/` | Calibration | Calibration report |

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
The terminal action is `aspirations-meta-update.sh` or a tree-node write. Never end
with a text summary of pattern synthesis or calibration.
