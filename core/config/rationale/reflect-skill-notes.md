# Rationale: /reflect skill notes (the history and reference text that moved out of the skill)

Referenced from `.claude/skills/reflect/SKILL.md`. /reflect loads on every reflection, so the
origin story behind Step 0.36 and two reference sections the model does not act on in a run
(the Integration Points map and the decay-formula note) moved here word for word, by
LLM-reduction inventory item 479; Step 0.35's origin paragraph followed, by item 546;
nothing was reworded. The skill keeps every step's
instructions and points here.

## Step 0.35: why the trigger is automated (rb-356 origin)

Originated from the PreCompact-gate release-scope bug: tests passed 15/15 while
the release predicate was a strict subset of the acquire predicate. The bug
was only caught by adversarial self-review with verification questions. This
step automates the trigger so the protocol fires without the user having to
ask for it.

## Step 0.36: why the two passes stay separate (rb-8720 origin)

Originated from the 2026-08-21 temp/scratchpad shipment review: a first
fresh-eyes pass probed every shipped predicate live and came back green over
territory where a second pass — asking WHEN each recorded value is computed
versus WHAT WINDOW its consumer treats it as covering — found two real
defects (a completion-time watermark stamp licensing an unobserved window,
and a bare-variable step). The passes caught DISJOINT defect sets; neither
question class reviews the other's.

## Integration Points

- **Called by `/aspirations`**: After every goal completion (spark check); `--batch-micro` at session-end consolidation
- **Called by `/aspirations-state-update`**: Step 8.75 after productive goal execution with notable outcomes
- **Called by `/review-hypotheses --learn`**: For each resolved hypothesis with `reflected: false` (horizon gate routes session→lightweight, short/long→full)
- **Calls `/replay`**: During full-cycle mode (Step 2.5) for hippocampal replay
- **Calls `/research-topic`**: When a knowledge gap is identified
- **Calls `/aspirations add`**: When a new aspiration emerges from patterns
- **Calls `/reflect-tree-update`**: Shared tree update protocol used by reflect-on-outcome (Hypothesis mode) and reflect-on-self (Patterns mode)
- **Calls `/tree maintain`**: When article counts cross thresholds (via `/reflect-tree-update`)
- **Updates discovery filters**: Adds new trap types to discovery lessons-learned
- **Updates evaluation calibration**: Adjusts evaluation weights based on calibration data
- **Updates pattern signatures** (via `pattern-signatures-add.sh`, `pattern-signatures-record-outcome.sh`): New signatures, accuracy updates, separation markers
- **Updates working memory** (via `wm-append.sh`): Encoding queue items from Step 2.5
- **Updates `agents/<agent>/developmental-stage.yaml`**: Schema operations (assimilation/accommodation)
- **Updates `meta/skill-gaps.yaml`**: Capability gap detection (Spark Q6) and skill underperformance (Spark Q7)

## Active Forgetting — Decay Formula Reference

retention_score = base_decay^days_since_last_access × (1 + retrieval_count × retrieval_boost)

Default parameters: base_decay=0.95, retrieval_boost=0.15.
See /reflect-maintain (Memory Curation mode) for full active forgetting procedures (interference detection,
reconsolidation windows, protection rules).
