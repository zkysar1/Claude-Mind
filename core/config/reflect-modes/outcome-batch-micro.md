<!-- Body of /reflect-on-outcome's Batch Micro mode. Moved verbatim from .claude/skills/reflect-on-outcome/SKILL.md (LLM reduction, research item 43, 2026-12-18) so the other modes stop loading it. Read only when the skill runs with --batch-micro. -->

## Mode: Batch Micro Reflection (--batch-micro)

Mode 1b of `/reflect` (router: `--batch-micro`, or first step of `--full-cycle`). Processes the whole micro_hypotheses array as one batch — never individual pipeline records. Session-end consolidation.

## Step 0: Load Conventions

`load-conventions.sh` with each `conventions:` name; read only returned paths. Empty output = all loaded — proceed.

## Step 1: Load Micro-Hypotheses

```
Bash: wm-read.sh micro_hypotheses --json
If slot is empty or null: return { micro_reflected: 0 } and exit
```

## Step 1.5: Auto-Settle Unresolved Micro-Hypotheses via resolves_when (g-303-34)

Why: `core/config/rationale/reflect-on-outcome.md`

```
settled = 0; pending = 0; unsettleable_no_signal = []; decisions = []
FOR EACH m in micro_hypotheses WHERE m.outcome is null (unresolved):
    IF m has no `resolves_when` field (legacy entry filed before g-303-34):
        # Cannot auto-settle without a named signal — leave null, flag for
        # filing discipline. Do NOT guess an outcome (that re-introduces noise).
        unsettleable_no_signal.append(m's claim/id)
        continue
    # resolves_when is a concrete signal BY CONSTRUCTION (the filing gate
    # requires it), so it is checkable against CURRENT observable state:
    # this session's goal outcomes, the named goal's status, the next
    # goal-selector ranking, the next ARC/OHS score, a tree/RB/guardrail state.
    Evaluate whether m.resolves_when has OCCURRED yet:
      - signal NOT yet observable (the later event has not happened):
            pending += 1                      # stays null — re-checked next batch
      - signal observable AND m's claim HELD:
            decisions.append({claim_prefix: <the start of m.claim, long enough to match only m>,
                              outcome: "confirmed", evidence: <the signal you read>})
            settled += 1
      - signal observable AND m's claim did NOT hold:
            decisions.append({claim_prefix: <as above>, outcome: "corrected", evidence: <the signal you read>})
            settled += 1
# Persist (g-378-18801): micro-settle stamps outcome, surprise, resolved_via, resolved_at and
# resolution_evidence on each micro a decision names, in ONE compare-and-set write it reads back.
IF settled > 0: echo '<JSON list of decisions>' | Bash: bash core/scripts/reflect-bookkeeping.sh micro-settle
# rc 2 = refused, nothing written (claim_prefix matches none or several, bad outcome, no evidence):
# fix that entry, re-run. rc 3 = write not confirmed: re-read the slot (Step 1) before re-running.
Log: "AUTO-SETTLE: {settled} resolved via resolves_when, {pending} signal-not-yet-observable, {len(unsettleable_no_signal)} legacy/no-signal"
IF len(unsettleable_no_signal) > 0:
    Log: "FILING-DISCIPLINE: {len(unsettleable_no_signal)} micro-hyps lack resolves_when (filed pre-g-303-34 or by a non-compliant site) and cannot auto-settle — all filing sites now REQUIRE the field."
```

## Step 1.6: Void Micro-Hypotheses That Can No Longer Settle (g-115-16985)

Void micros past a stated age or naming a gone/evicted resolver — an exit, not a score. After Step 1.5, before Step 2; dry-run first. Mechanics: `core/config/conventions/micro-void.md`.

## Step 2: Compute Batch Statistics

```
# Read-only without --apply. The payload carries total, confirmed, corrected, voided,
# unresolved, accuracy_pct, by_category, overconfident_misses (conf >= 0.80 and corrected),
# underconfident_hits (conf <= 0.40 and confirmed), unreadable_confidence[], surprises[],
# actionable_discoveries (Step 6).
Bash: bash core/scripts/reflect-bookkeeping.sh batch-micro
```

## Step 3: Identify Surprises for Promotion

```
# surprises[] is the promotion list (core/config/memory-pipeline.yaml
# micro_hypothesis_consolidation): surprise >= 7 (corrected: round(conf*10); confirmed:
# round((1-conf)*10)), or conf >= 0.90 and corrected, or conf <= 0.30 and confirmed. Each row
# carries encoding_score = 0.50 + surprise/20 (capped at 1.0). Step 4's --enqueue puts each row on
# encoding_queue as observation "MICRO: {claim} — predicted {pct}% → {outcome}", priority_class
# micro_surprise, source_horizon micro and the category's tree node as target_article (null when
# it has none), skipping one already queued. Nothing to append by hand.
```

## Step 4: Update Aggregate Stats

```
# ONE command (g-378-18801): counts the settled micros into pipeline meta (counted-once rule,
# g-115-2439), rewrites last_session_stats, prunes the counted micros, reads both back. Run it
# AFTER Step 1.5 persisted the settlements; it reads the live slot, never stdin (guard-5959).
Bash: bash core/scripts/reflect-bookkeeping.sh batch-micro --apply --cycle-id <cycle-id> --enqueue --journal
# --enqueue: Step 3's queue items first ("enqueue": enqueued, already_queued); rc 3
# enqueue_failed = nothing counted yet, and a re-run skips what already landed.
# <cycle-id>: ONE id per reflect cycle, the SAME id on a second pass of it (a recurring goal:
# <goal-id>-occ<N>; else reflect-<agent>-<UTC date>T<HHMM>).
# rc 0/1 = applied (read "applied"); rc 2 = refused before any read; rc 3 = refused or incomplete
# ("error"): fix the cause and RUN THE SAME COMMAND AGAIN, it never counts a micro twice
# (stats_empty: first apply in this world, add --init-stats; unrecognised_outcomes: that micro was
# KEPT, not counted, correct its outcome by hand). Why: core/config/rationale/batch-micro-apply.md

# (RETIRED g-115-2624) The former "resolved_hypotheses += confirmed+corrected"
# hand-increment of developmental-stage.yaml is REMOVED. That LLM-discretionary
# writer never fired in practice (counters sat at 0 beside their own fresh
# evidence.pipeline_resolved sibling — ZDS omni code-read 2026-07-18);
# current_assessment.resolved_hypotheses is now script-written by
# competence-assess.py as evidence.pipeline_resolved (single source). Do NOT
# hand-write developmental-stage.yaml here.
```

## Step 5: Journal Entry

```
# --journal (Step 4) appends "## Micro-Hypothesis Batch — <cycle-id>": totals, accuracy,
# promoted count, categories, each surprise and the self-model notes, via journal-append.sh
# --block, read back. Read the "journal" field: "ok (<file>)", or "failed"/"skipped" with why.
# Write the block by hand only on "failed", or when an rc 3 "skipped" says so.
```

## Step 6: Actionable Work Check

The payload's `actionable_discoveries` already carries the two counted rules (3+ promotions in one category, MEDIUM; 2+ overconfident misses in one category, HIGH). Add the judgement:

```
IF any promoted micro-hypothesis directly implies a fix, investigation, or research need:
    actionable_discoveries.append({category: relevant_category, insight: "{what the surprise reveals}",
        suggested_work: "{specific action needed}", priority: "MEDIUM"})
```

## Step 7: Return Batch Result

```yaml
batch_micro_result:
  total: N
  confirmed: N
  corrected: N
  accuracy_pct: N.N
  promoted_to_encoding: N
  by_category: {category: {total, confirmed, accuracy}}
  self_model_insights:
    - "Overconfident about {category}: {N} high-confidence misses"
    - "Underconfident about {category}: {N} low-confidence hits"
  actionable_discoveries: [...]  # from Step 6, empty list if none
Bash: echo "reflect-on-outcome phase documented"
```

---
