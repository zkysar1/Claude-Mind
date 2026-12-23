---
name: reflect
description: "Orchestrates Reflexion-based learning: dispatches to /reflect-on-outcome (hypothesis ABC chains, execution patterns, batch micro-hypotheses), /reflect-on-self (pattern synthesis, Level 2 self-model, calibration), or /reflect-maintain (memory curation, active forgetting, aspiration grooming) based on --mode. Use whenever the aspirations loop hits a reflection cadence, a hypothesis resolves, the user asks to \"reflect on recent work\", or after major outcomes that warrant pattern extraction."
user-invocable: false
triggers:
  - "/reflect"
parameters:
  - name: mode
    description: "Reflection mode: --on-hypothesis, --on-execution, --extract-patterns, --calibration-check, --full-cycle, --curate-memory, --curate-aspirations, --batch-micro"
    required: false
execution_history:
  total_invocations: 0
  outcome_tracking:
    successful: 0
    unsuccessful: 0
    success_rate: 0.0
  last_invocation: null
  known_pitfalls: []
  reconsolidation_trigger: "After 10 invocations with declining success rate, trigger skill review"
conventions: [pipeline, reasoning-guardrails, pattern-signatures, handoff-working-memory]
minimum_mode: assistant
revision_id: "skill-bootstrap-reflect-8f539f"
previous_revision_id: null
---

# /reflect — Reflexion-Based Self-Learning Engine

Generates structured reflections from hypothesis outcomes, extracts reusable strategies, tracks violations of expectation, and synthesizes hierarchical insights. This is the core self-learning mechanism — it turns raw outcomes into institutional knowledge.

Based on: Reflexion (Shinn 2023), ABC Method, Generative Agents (Park 2023), VoE metacognitive framework.

## Quick Links

| Sub-skill | Mode | Purpose |
|-----------|------|---------|
| [/reflect-on-outcome](../reflect-on-outcome/SKILL.md) | `--on-hypothesis`, `--on-execution`, `--batch-micro` | Outcome reflection: hypothesis ABC chains, execution patterns, batch micro |
| [/reflect-on-self](../reflect-on-self/SKILL.md) | `--extract-patterns`, `--calibration-check` | Self-model: pattern synthesis, strategy extraction, calibration |
| [/reflect-maintain](../reflect-maintain/SKILL.md) | `--curate-memory`, `--curate-aspirations` | Maintenance: memory curation, aspiration grooming |
| [/reflect-tree-update](../reflect-tree-update/SKILL.md) | *(shared protocol)* | Propagate tree changes upward |

**Related skills:** [/replay](../replay/SKILL.md) (hippocampal replay), [/aspirations-spark](../aspirations-spark/SKILL.md) (Phase 6.5 immediate learning)

## Parameters

- `--on-hypothesis <hypothesis-id>` — Reflect on a single resolved hypothesis (session/short/long horizon)
- `--on-execution` — Reflect on a goal execution outcome (pattern signatures, contradiction detection, investigation goals)
- `--batch-micro` — Batch-reflect on micro-hypotheses from working memory (session-end)
- `--extract-patterns` — Mine all resolved hypotheses for reusable strategies
- `--calibration-check` — Analyze confidence calibration across all hypotheses
- `--full-cycle` — Run all reflection modes in sequence (includes --batch-micro)
- `--curate-memory` — Retire stale/low-utilization strategies, guardrails, reasoning bank entries, and pattern signatures
- `--curate-aspirations` — Groom stuck goals whose evidence has converged (backlog grooming)
- `--level N` — Reflection depth (0=episode, 1=pattern, 2=strategic). Default: auto-detect

## Step 0: Load Conventions

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

## Step 0.1: Stamp reflection cadence (G5 of Phase 1.5)

**Step 0.1: Stamp reflection cadence** — Step 0.3's `--stamp <mode>` (the --mode arg, e.g. "on-execution", "full-cycle") writes `wm.last_reflection_at` and a `world/reflection-history.jsonl` row (Signal #13, world/conventions/self-program-evolution.md); never blocks /reflect. A `stamp: NOT STAMPED` line or exit 2's stamp note: do what it says, once. No stamp line at all (it died first): `reflection-cadence-stamp.sh <mode>`, once.

## Step 0.3: Load Meta-Reflection Strategy

```
# Step 0.3: Load Meta-Reflection Strategy
Bash: reflect-triggers.sh [--goal G --files-touched N --surprise S --record] --stamp <mode>   # bracket only with goal context
# No goal id, or exit 2 on one: pass --category C --text "<title or claim>" in place of --goal;
# but when its error says "pass --source" (the id is in both queues), add --source world|agent.
# Prints from meta/reflection-strategy.yaml only what Steps 0.3-0.36 use: the advisory
# tunables (depth_allocation, trigger_overrides, skip_conditions, category_depth_overrides,
# mode_preferences), the newest 3 roi_history entries, the types with data, the depth
# multiplier and both review verdicts. --goal reads the goal's category, text, priority
# and episodes from the goal store. --files-touched = files this goal changed; count your
# own diff.
# --record writes each fired review's two counters (Steps 0.35/0.36).
# - roi_history notes: READ THEM. This is the only place a prior cycle records what
#   it FOUND. guard-2095: without it, consecutive cycles re-derive the same finding —
#   measured 2026-07-31, a cycle re-derived a defect the previous day had already
#   encoded as rb-5577, and the duplicate filing was avoided only because an
#   unrelated dedup retrieval happened to run.
#   PAIR THIS WITH guard-1868, WHICH POINTS THE OPPOSITE WAY: the prior note is a
#   CLAIM, not a verdict, and because it reads as settled it is the note LEAST likely
#   to be re-checked. Consult the prior finding, then re-measure its load-bearing
#   assertion; never inherit it whole. Both halves are load-bearing and the same day
#   proved each — consulting rb-5577 prevented a duplicate goal, AND re-measuring it
#   showed its stated cause was wrong.
# These are advisory — structural rules (horizon gating) still apply.

# MR-Search quality-driven depth (Priority 2): apply each listed type's rate as
# advisory weight on depth_allocation for that type only. "none" (total < 3 for every
# type; total 0 means no data, not ineffective) keeps the default allocation. Only
# spark reflections are tagged today (Phase 6.5), so hypothesis and execution show 0.
# MR-Search adaptive depth (Priority 6): apply the printed multiplier as advisory
# guidance to sub-skill invocations. no_goal_context in --full-cycle: skip it.
```

## Step 0.5: Load Context for Reflection

Before loading the hypothesis, load background knowledge for informed analysis.

Bash: retrieve.sh --category {hypothesis.category} --depth medium
# Returns JSON with tree_nodes, reasoning_bank, guardrails, pattern_signatures,
# experiences, beliefs, experiential_index. All retrieval counters already incremented.

Use retrieved context to:
- Compare ABC chain against known patterns (did we use the right strategy?)
- Check if any guardrail should have fired (failure prevention analysis)
- Assess whether beliefs need updating based on this outcome
- Identify if a pattern signature matched (or should have matched)

Step 0 runs ONCE per /reflect invocation. Context is available to the invoked sub-skill. For --full-cycle mode with multiple hypotheses, cache context per category — don't re-retrieve for same category.

## Step 0.35: Adversarial Review Check (rb-356 origin)

Originated from the PreCompact-gate release-scope bug: tests passed 15/15 while
the release predicate was a strict subset of the acquire predicate. The bug
was only caught by adversarial self-review with verification questions. This
step automates the trigger so the protocol fires without the user having to
ask for it.

```
# Step 0.35: Adversarial Review trigger check — the verdict is Step 0.3's
# adversarial_review line (no_goal_context in --full-cycle: skip)
IF adversarial_review FIRED:
    # Surface the protocol questions so the sub-skill incorporates them
    # into its ABC chain / pattern synthesis / encoded lessons.
    Emit: "ADVERSARIAL_REVIEW_TRIGGERED (matched: {matched}, files: {files_touched})"
    Emit: the printed protocol lines  # the 4 questions

    # Counters (does the pattern pay for itself?): Step 0.3's `recorded` lines wrote
    # last_triggered and times_fired. Exit 4: write only each counter stderr names,
    # once, as it says; never re-run --record. A bug the protocol surfaces: the
    # sub-skill bumps adversarial_review.times_caught_bug with meta-set.sh.

# These questions are advisory guidance for the reflection sub-skill — they do
# not block the reflection or change routing. They join retrieval_context so
# the sub-skill naturally addresses them during pattern extraction.
```

## Step 0.36: Two-Pass Review Check (rb-8720 origin)

Why the two passes stay separate: `core/config/rationale/reflect-skill-notes.md` § Step 0.36.

```
# Step 0.36: Two-pass review trigger check — same shape and gating as Step 0.35;
# the verdict is Step 0.3's two_pass_review line
IF two_pass_review FIRED:
    Emit: "TWO_PASS_REVIEW_TRIGGERED (matched: {matched}, files: {files_touched})"
    Emit: the printed protocol lines  # the two passes' question classes

    # Counters: as Step 0.35. The three leaves are audit_only in core/config/meta.yaml
    # (mc-800/801/802 class), so backpressure cannot erase the record of a fire.
    # A bug the protocol surfaces bumps two_pass_review.times_caught_bug with meta-set.sh.

# Advisory, like Step 0.35 — the emitted passes join retrieval_context. The one
# non-negotiable: run pass 1 and pass 2 as SEPARATE sweeps over the same files,
# never merged into one walkthrough — merging is what re-blinds pass 2.
```

## Mode Routing

### `--on-hypothesis <hypothesis-id>` — Single Hypothesis Reflection

Reflect on one resolved hypothesis with full ABC chain analysis, pattern extraction,
belief updates, and knowledge reconciliation. Handles horizon gating (micro → error,
session → lightweight path, short/long → full pipeline).

invoke /reflect-on-outcome Mode: Hypothesis with: hypothesis-id, retrieval_context from Step 0
# Sub-skill handles Steps 0.5-9: horizon gate, load, ABC chain, differentiated extraction,
# contrastive extraction, experience archival, encoding score, textual reflection,
# domain-specific, violation, source tracking, journal, accuracy, pattern signatures,
# entities, beliefs, contradictions, process-outcome, context gaps, strategy tracking,
# experiential index, spark check, knowledge reconciliation, tree growth, snapshot invalidation.

### `--on-execution` — Execution Outcome Reflection

Reflect on a goal execution outcome that was notable (mistake, surprise, recurring
pattern). Handles pattern signatures and contradiction detection that Phase 6.5
(immediate learning) does not cover. Creates investigation goals for findings
that need follow-up. Lightweight — no ABC chains, no horizon gating.

```
invoke /reflect-on-outcome Mode: Execution with: goal, result, outcome_class, retrieval_context from Step 0
# Sub-skill handles Steps 0.5-5: notability gate, pattern signatures, contradiction
# detection, investigation goal creation, experience archival, journal entry.
```

### `--batch-micro` — Batch Micro-Hypothesis Reflection

Batch-process micro-hypotheses from working memory (session-end).
Computes batch stats, promotes surprises, updates aggregate pipeline stats.

invoke /reflect-on-outcome Mode: Batch Micro with: retrieval_context from Step 0
# Sub-skill handles Steps 1-7: load micros, batch stats, surprise promotion,
# aggregate stats, journal, actionable work check, return batch result.

### `--extract-patterns` — Pattern Extraction

Mine all resolved hypotheses for reusable strategies and Level 2 strategic self-model.

invoke /reflect-on-self Mode: Extract Patterns with: retrieval_context from Step 0
# Sub-skill handles Steps 1-5: load resolved, Level 1 pattern synthesis,
# strategy extraction, Level 2 strategic self-model, update knowledge base.

### `--calibration-check` — Confidence Calibration

Analyze confidence calibration across all hypotheses.

invoke /reflect-on-self Mode: Calibration with: retrieval_context from Step 0
# Sub-skill handles Steps 1-4: bin by confidence, calculate accuracy,
# self-consistency check, update calibration data.

### `--curate-memory` — Memory Curation

Retire stale/low-utilization strategies, guardrails, reasoning bank entries,
and pattern signatures. Includes active forgetting reference formulas.

invoke /reflect-maintain Mode: Curate Memory with: retrieval_context from Step 0, scope (if provided)
# Sub-skill handles Steps 1-4: gather candidates, evaluate (agent judgment),
# execute retirements, journal. Plus active forgetting: decay model,
# retrieval strengthening, interference detection, reconsolidation.

### `--curate-aspirations` — Aspiration Grooming

Detect stuck goals whose evidence has converged. Cross-reference pending/blocked
goals against experience archive and knowledge tree. Complete, skip, or re-scope
goals that can be resolved from existing data.

invoke /reflect-maintain Mode: Curate Aspirations with: retrieval_context from Step 0, scope (if provided)
# Sub-skill handles Steps 1-4: gather candidates, evidence cross-reference,
# execute decisions, journal.

### `--full-cycle` — Full Reflection Cycle

Run all reflection modes in sequence: the comprehensive learning pass. Its steps
live in `core/config/reflect-modes/full-cycle.md`, read only in this mode. Read that
file in full and follow it as this section's body; every step, order and gate in it
applies exactly as written there.

---

Integration points and the decay formula: `core/config/rationale/reflect-skill-notes.md`.

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
