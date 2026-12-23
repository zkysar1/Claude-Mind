<!-- /review-hypotheses Mode 3: read by .claude/skills/review-hypotheses/SKILL.md only when it runs --accuracy-report or --category-comparison. Moved there verbatim from the skill (LLM-reduction item 65, 2026-12-18) so a load in another mode does not carry this body. -->

## Mode 3: Accuracy Report (`--accuracy-report`)

### Step 1: Load the Full Scoreable Population (resolved AND archived)

```
# The script reads the union of `pipeline-read.sh --stage resolved` and
# `pipeline-read.sh --stage archived` (the live store plus its archive, deduped by
# id, live wins). BOTH are required: resolved alone is a SURVIVORSHIP FILTER, as
# records migrate to archived as they age and most scoreable CONFIRMED/CORRECTED
# records sit there (g-115-3594). It scores CONFIRMED + CORRECTED only (EXPIRED /
# UNRESOLVABLE are in neither term), runs hypothesis_corpus's controls (incl. the
# reconcile against `pipeline-read.sh --accuracy`) and prints the Step 2 block.
# Exit 2: a store or the independent count could not be read; exit 4: a control
# failed. Either way stdout is empty: report nothing until a re-run exits 0.
Bash: hypothesis-accuracy-breakdown.sh
Bash: meta-read.sh meta-knowledge/_index.yaml  # existing meta-data

# Include micro-hypothesis batch stats from pipeline metadata.
# Micro stats are stored in pipeline-meta.json under micro_hypothesis_stats.
# These aggregate across sessions — each session-end consolidation appends batch totals.
Bash: pipeline-read.sh --meta → micro_hypothesis_stats (if exists)
```

### Step 2: Calculate Metrics

The script's output IS the Step 2 `accuracy:` block: `population` (scoreable
total, the resolved/archived/other split, archived share, excluded, measured_at,
meta_cross_check_pct), `overall` with the trend as two counted windows (last 10
vs previous 10 by outcome_date), `by_category` (with confidence_avg and
calibration_error), `by_hypothesis_type`, `by_evaluation_method`,
`by_research_depth`, `by_time_horizon`, the five `confidence_calibration` bins,
`source_reliability` and `streaks`. `--json` gives the same as JSON.

Report every figure as the script prints it, `N/M = pct`, never a bare
percentage: `85.7%` reads identically whether its denominator is 7 or 84, and a
per-category denominator is often 1–7. An axis line `field present 0/N` means
the records do not carry that field (`evaluation_method` is written by no code
path): say the breakdown is unavailable, never "0 of every method". The trend's
`up`/`down` is arithmetic only: judge what it means from the two windows' n.

### Step 3: Hypothesis Testing

If 20+ resolved hypotheses, test hypotheses:

```
H1: "Deep research outperforms quick evaluations"
H2: "Category X outperforms category Y"
H3: "Hypotheses with source X outperform those without"
H4: "Higher-confidence hypotheses are more predictable"
H5: "Shorter time horizons are more predictable (compare micro→session→short→long)"
H6: "Micro-hypothesis accuracy correlates with self-model accuracy (are we good at predicting our own behavior?)"

For each: compare groups, note significance, write to
world/knowledge/strategies/hypothesis-results.md
```

### Step 4: Update Meta-Memory

```
Bash: meta-set.sh meta-knowledge/_index.yaml  # update with all accuracy figures
Update aspirations meta via Bash: `aspirations-meta-update.sh --source agent <field> <value>`
```

### Step 5: Strategy Recommendations

```
1. Categories to focus on (accuracy > 70%)
2. Categories to reduce (accuracy < 40%)
3. Confidence calibration adjustments
4. Evaluation weight adjustments
5. Research depth recommendations
6. Source reliability actions
```
