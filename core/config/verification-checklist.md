# Post-Test Verification Checklist

> **Note:** This file is a comprehensive reference catalog. It is too large to load
> in a single LLM context window (~50K tokens). Actively-evaluated checks live in
> the registry `core/config/verify-learning-checks.jsonl` — moved out of
> `.claude/skills/verify-learning/SKILL.md` on 2026-08-18 (g-115-6689) because
> inline they exceeded the skill-injection ceiling and were silently truncated.
> When adding checks for new features, add them to the registry via
> `verify-check-registry.sh add`, never inline in SKILL.md, where a check is
> installed and never run (guard-4767). Use this file for targeted per-section
> deep dives.

Domain-specific checks: `core/config/verification-checklist-domain-specific.md` (foundational) + `world/verification-checklist.md` (agent-discovered). Both read by /verify-learning.

Use this after running a fresh `/start` → `/stop` test cycle. Read the state files and verify each item below. For each item, report PASS, FAIL, or N/A (if the agent didn't reach that stage).

---

## A. Core Agent Lifecycle

1. State machine: `agents/<agent>/session/agent-state` contains "IDLE" (stopped correctly)
2. Journal entries: `agents/<agent>/journal/` has session logs with dated entries
3. Aspirations progress: `world/aspirations.jsonl` — goals attempted, sparks fired
4. Aspirations meta: `world/aspirations-meta.json` — session_count, readiness_gates
5. Aspirations archive: `world/aspirations-archive.jsonl` — completed aspirations moved here
6. Evolution log: `meta/evolution-log.jsonl` — evolution events logged
7. Developmental stage: `agents/<agent>/developmental-stage.yaml` — should be `exploring` (first run)
8. Working memory: `Bash: wm-read.sh --json` — should be reset (all slots null/empty) after consolidation. Has `slot_meta` section.
9. Pipeline activity: `pipeline-read.sh --counts` — did it discover, evaluate, or activate any hypotheses?
10. Knowledge tree index: `world/knowledge/tree/_tree.yaml` — nodes registered with `article_count`, `growth_state`, `confidence`, `capability_level`, interior/leaf distinction via `node_type`. All scoring/structural metadata lives exclusively in `_tree.yaml` (split-by-nature schema).
11. No `world/knowledge/research-queue.yaml` exists (queue eliminated — aspirations handles topic selection)
12. No `world/knowledge/_index.yaml` exists (index consolidated into `_tree.yaml`)
13. Graceful stop signal: `session-signal-set.sh stop-requested` succeeds while RUNNING (no guard blocks it). Signal lifecycle: set → exists (exit 0) → clear → exists (exit 1) — but the clear step MUST pass `--force` (g-373-16): a signal this check just SET is newer than the session's `binding.yaml` `started_at` with no `stop-loop` beside it, which is exactly the live-unhandled-stop shape `session.py::live_stop_decision` refuses, so the bare clear correctly exits 1 here. `--force` is the sanctioned deliberate override and is what a lifecycle smoke test wants; do NOT read the bare refusal as a regression.
14. Graceful stop cleanup: after `/stop` + `/start` cycle, no `agents/<agent>/session/stop-requested` or `agents/<agent>/session/iteration-checkpoint.json` files remain (cleaned by /start).
15. **Runtime**: After `/stop` during mid-iteration execution, journal should contain entry for the interrupted goal (written by Phase -1.4 obligation recovery, not lost).

---

## B. ALMA Improvements (Context Quality Feedback Loop)

1. `retrieve.sh --category <cat> --depth medium` returns JSON with tree_nodes, reasoning_bank, guardrails, pattern_signatures, experiences, beliefs, experiential_index
2. `core/config/hypothesis-conventions.md` / `core/config/knowledge-conventions.md` context manifest has `context_quality` sub-section with 4 fields (usefulness, most_valuable_source, least_valuable_source, chain_note)
3. `hypothesis-resolve-move.sh` (`review-hypotheses` Step 4.2) initializes `context_quality: pending` on resolved short/long records
4. `review-hypotheses` Step 4.5 rates context quality after resolution
5. `reflect-on-outcome` (Hypothesis mode) Step 7.7d finalizes pending context quality ratings
6. `reflect-on-outcome` (Hypothesis mode) Step 7.7f aggregates quality data into experiential index (runs AFTER 7.7d)
7. `core/config/evolution-triggers.yaml` has 6th trigger `context_retrieval_ineffectiveness`
8. `world/evolution-triggers.yaml` has matching initial state entry for trigger #6
9. `aspirations` Phase 9 comments list trigger #6 with `gap_frequency` + `usefulness_rate` checks
10. `core/config/evolution-triggers.yaml` has 7th trigger `evolution_cadence` (sessions_without_evolution: 7, cooldown_sessions: 5)
11. `world/evolution-triggers.yaml` has matching initial state entry for `evolution_cadence`
12. `core/config/evolution-triggers.yaml` `modifiable:` has `evolution_cadence_sessions` with bounds {min: 3, max: 15, default: 7}
13. `aspirations-evolve/SKILL.md` Step 6 calls `aspirations-meta-update.sh last_evolution` after logging
14. `core/config/evolution-triggers.yaml` has 8th trigger `evolution_goal_cadence` (goals_without_evolution: 15, cooldown_sessions: 0)
15. `world/evolution-triggers.yaml` has matching initial state entry for `evolution_goal_cadence`
16. `core/config/evolution-triggers.yaml` `modifiable:` has `evolution_goal_cadence_goals` with bounds {min: 8, max: 30, default: 15}
17. `aspirations/SKILL.md` Phase 9 Part A.1 checks `goals_since_last_evolution >= evolution_goal_cadence.goals_without_evolution`
18. `aspirations/SKILL.md` Phase -0.5 initializes `productive_goals_this_session`, `last_evolution_goal_count`, and `session_signals`
19. `aspirations/SKILL.md` `productive_goals_this_session` increment is AFTER all reclassification (per-goal + global anti-drift)
20. `aspirations/SKILL.md` global anti-drift fires at threshold 8 (higher than per-goal threshold 5)
21. `aspirations-learning-gate/SKILL.md` Phase 9.8 reads threshold from `meta/reflection-strategy.yaml` → `mode_preferences.full_cycle_cadence_goals`
22. `aspirations-learning-gate/SKILL.md` Phase 9.8 has team-aware deferral (checks coordination board for orchestrator)
23. `meta/reflection-strategy.yaml` has `mode_preferences.full_cycle_cadence_goals: 15`
24. `aspirations-learning-gate/SKILL.md` inputs include `productive_goals_this_session` (separate from `goals_completed_this_session`)
25. **Runtime**: After 15+ productive goals, journal should contain "OBLIGATION: full-cycle reflection" entry
26. **Runtime**: After 15+ goals without evolution, evolution log should contain `evolution_goal_cadence` trigger entry

---

## C. HindSight Improvements (Knowledge Retrieval)

1. `retrieve.py` depth limits: all levels return up to 50 tree nodes and 25 experiences (no longer differentiated by depth)
2. `core/config/hypothesis-conventions.md` / `core/config/knowledge-conventions.md` context manifest tracks `retrieval_channels` list
6. `core/config/hypothesis-conventions.md` / `core/config/knowledge-conventions.md` has Entity Cross-Links section with format, types, resolution rules
7. `core/config/tree.yaml` has `entity_index` config (max_entities: 200) and `initial_state` entry
8. **RETIRED — do NOT check for `entity_index` entries; empty IS the expected state.** Decided g-115-2047 (2026-07-12), re-verified g-115-6601 (2026-09-05). `entity_index` is permanently `{}` fleet-wide: no script or daemon endpoint writes it, `reflect` Step 7.5b is retired, and `research-topic` Step 3's direct index write is permission-dead. Every reader (`tree_match.py` Strategy 2, `retrieve.py`, `tree-accuracy-sync.py`, `build-agent-context.py`, `coordination_merge.py`) defaults to an empty dict and no-ops gracefully, so the dormant infrastructure is harmless and forward-compatible. Entity-style cross-linking is SUPERSEDED by the `embedding` channel (`embedding_tree_channel_enabled: true` in `core/config/tree.yaml`; per-box index at `mind_api/state/retrieval-embedding-index/`; same 2.5 channel weight). **The supersession claim is NOT established — do not read this item as an all-clear.** A first measurement (`iaus-dead-zone` -> `iaus-scoring-failures` at rank 1) appeared to confirm it and was CONFOUNDED: both strings share the token `iaus`, so plain substring matching explains the hit with no embedding involvement. Re-measured 2026-09-05 using entities that share ZERO tokens with their declaring node's key — `cognitive-architecture`/`coala-mapping`, `inworld`/`indie-ai-launch-strategies`, `behavior-tree`/`npc-intelligence` — the declaring node was absent from the top 15 in **3 of 3**. Title-absent declared entities are therefore NOT currently reachable, and `embedding` does not cover the capability `entity_index` would provide. Still true: g-115-2047 is a real prior decision and the embedding channel is live. OPEN: whether to build the derivation after all. Do NOT file an empty `entity_index` as a defect, and do NOT cite this item as proof it is fine — the build/retire question is unsettled (g-115-6601).

---

## D. ReasoningBank Improvements (k-Bounded Retrieval + Contrastive)

1. `retrieve.py` loads active reasoning bank entries **BOUNDED**, and increments retrieval_count on the RETURN SET only: domain entries capped at `SUPPLEMENTARY_CAPS[depth]` (shallow 20 / medium 40 / deep 80), universal (framework) entries at `UNIVERSAL_RB_CAP` = 5. **This item read "loads ALL active reasoning bank entries and increments retrieval_count on each" until 2026-09-07 — that is pre-2026-05-09 behaviour, and the STALE CHECKLIST LINE was the live defect, not the code** (g-115-3570; the audit that inherited the claim re-derived it from here and had to be falsified against source). The bump-set==return-set invariant is load-bearing and documented in `load_reasoning_bank`'s docstring: bumping the ELIGIBLE set instead of the RETURNED set drives `helpful/rc` toward 0 for cap-rejected records, which then sink in ranking and never recover. Its code carries an explicit `DO NOT bump unconditionally` comment — read it before ever restoring the old wording.
2. `retrieve.py` loads active guardrails bounded the same way — `load_guardrails` caps at `SUPPLEMENTARY_CAPS[depth]` and bumps only what it returns (same invariant, same 2026-09-07 correction as item 1).
3. `retrieve.py` increments retrieval counters atomically (writes back to source JSONL files)
4. `core/config/hypothesis-conventions.md` / `core/config/knowledge-conventions.md` / `core/config/conventions/reasoning-guardrails.md` has Reasoning Bank Retrieval Rules section (k-bounds, ranking, when_to_use format)
7. `core/config/hypothesis-conventions.md` / `core/config/knowledge-conventions.md` / `core/config/conventions/reasoning-guardrails.md` has Utilization Tracking section with full schema (retrieval_count, times_helpful, times_noise, times_active, times_skipped, utilization_score)
8. `core/config/hypothesis-conventions.md` / `core/config/knowledge-conventions.md` / `core/config/conventions/reasoning-guardrails.md` reasoning bank entry types include `contrastive`
9. `reflect` Step 2.6 contrasts CONFIRMED/CORRECTED pairs in same category to create contrastive rb entries
10. `reflect` Step 7.7f Part 2 updates utilization scores based on context_quality and deliberation
11. **Runtime**: If any rb entries were created, check via `reasoning-bank-read.sh --id <id>` that they have `when_to_use` and `utilization` fields

---

## E. AgentEvolver Improvements (Process-Outcome Dual Score)

1. Step-attribution data loaded from session snapshot (boot Step 2.5), not retrieve.sh
2. `core/config/hypothesis-conventions.md` / `core/config/knowledge-conventions.md` documents `process_score` and `dual_classification` on resolved records
5. `core/config/hypothesis-conventions.md` / `core/config/knowledge-conventions.md` process_quality formula comment says `confidence if CONFIRMED else (1.0 - confidence)`
6. `reflect` Step 2.5 extracts `when_to_use` from ABC antecedents for both wins and losses
7. `reflect` Step 2.5 has dual_classification modulation logic (defers if not yet computed)
8. `reflect` Step 7.6c computes `process_quality = confidence if CONFIRMED else (1.0 - confidence)` and `dual_classification` via confidence >= 0.60 threshold
9. `reflect` Step 7.6c computes `dual_classification` (earned_confirmed/lucky_confirmed/unlucky_corrected/deserved_corrected)
10. `hypothesis-resolve-move.sh` (`review-hypotheses` Step 4.2) writes `dual_classification` and `process_quality` from `reflect-bookkeeping.sh dual-classification`, flat and under `process_score`, on resolved short/long records
11. **Runtime**: If any hypotheses were resolved and reflected, check resolved records for `process_score` section

---

## F. Cross-Cutting Integration

1. All skills use `retrieve.sh --category --depth` for context loading (reflect, review-hypotheses, research-topic, replay, prime)
2. `CLAUDE.md` references `retrieve.sh` in Memory Tree and Context Loading sections
3. `core/config/hypothesis-conventions.md` / `core/config/knowledge-conventions.md` context_consulted section says "populated when retrieve.sh loads context"
4. Knowledge tree: `world/knowledge/tree/_tree.yaml` — L2+ nodes created if research occurred, L3+ from DECOMPOSE if /tree maintain ran
5. No orphan state: `pipeline-read.sh --counts` stage counts match `pipeline-recompute-meta.sh` recount
6. No stale signals: `agents/<agent>/session/loop-active` exists if the loop ran; `agents/<agent>/session/stop-loop` exists if stopped

---

## G. Known Design Limitations (verify these are NOT bugs)

1. Step 2.5 `dual_classification` modulation always defers on first reflection (process_score is null until Step 7.6c runs later) — this is expected, not a bug
2. Entity types in config are `[person, organization, concept, metric, event]` — these are informational, not enforced
3. Temporal retrieval uses preset windows (recent/month/quarter/all), not arbitrary date ranges — by design

---

## H. Recursive Tree (Depth Growth)

1. `core/config/tree.yaml` has `_tree_entry_node` generic template with `article_count` and `growth_state`
2. `core/config/tree.yaml` has `decompose_threshold` in config and modifiable sections
3. the `/tree maintain` procedure (`core/config/tree-modes/maintain.md`) has DECOMPOSE operation (triggers on monolithic leaves > decompose_threshold lines)
4. the `/tree maintain` procedure (`core/config/tree-modes/maintain.md`) has REDISTRIBUTE operation (triggers on interior nodes with body > decompose_threshold — fixes content left behind when SPROUT creates children)
5. `aspirations-consolidate/SKILL.md` step 6 lists all 8 ops: DECOMPOSE, REDISTRIBUTE, DISTILL, SPLIT, SPROUT, MERGE, PRUNE, RETIRE (omitting DISTILL/RETIRE prevents utility-based tree curation)
6. `tree/SKILL.md` SPLIT computes paths from `_tree.yaml` parent, not hardcoded domain
7. the `/tree maintain` procedure (`core/config/tree-modes/maintain.md`) SPLIT has depth guard (`parent.depth + 1 > D_max` → abort)
8. `reflect/SKILL.md` Tree Update Protocol creates child articles at leaf nodes (not append to L2)
9. `reflect/SKILL.md` Tree Update Protocol propagates recursively up parent chain
10. `core/config/knowledge-conventions.md` documents interior vs leaf invariant
11. `retrieve.py` depth names (shallow/medium/deep) map to numeric limits (3/7/12), not L1/L2/L3
12. **Runtime**: `_tree.yaml` has `article_count` and `growth_state` on all nodes
13. **Runtime**: L3+ nodes exist (directories created under L2 nodes that were decomposed)
14. **Runtime**: No hardcoded depth references remain: `grep -r "L2 topic\|L3 subtopic\|parent L1\|L2/L3\|depth: medium (L" .claude/skills/ core/config/` returns 0
15. **Runtime**: Growth is structural, not line-count (the `decompose_threshold` line trigger is retired, and `/tree edit` sets no `growth_state`: `ready_to_decompose` is read by nothing): `tree-read.sh --validate` reports `locality.k_violations.count` 0, or each node it lists has a REGROUP entry in `tree_growth_log` or carries `redistribute` in `maintain_exempt`
16. **Runtime**: Tree depth stats show L3+ nodes after research sessions (`tree-read.sh --stats` → `by_depth.3` > 0)
17. **Runtime**: `tree-read.sh --decompose-candidates` returns empty (all leaves under threshold), OR `tree_growth_log` includes DECOMPOSE entries for oversized leaves
18. **Runtime**: `tree-read.sh --redistribute-candidates` returns empty (all interior bodies under threshold), OR `tree_growth_log` includes REDISTRIBUTE entries for oversized interiors
19. the `/tree maintain` procedure (`core/config/tree-modes/maintain.md`) has "Completion Criteria" section with 5 success conditions and 3 failure states (structural enforcement against identify-without-executing)
20. `core/config/tree.yaml` has `max_decompose_per_invocation: 7` in config and modifiable sections
21. `core/config/tree.yaml` has `max_redistribute_per_invocation: 5` in config and modifiable sections

---

## I. Tree Script Access Layer

1. `core/scripts/tree.py` exists with `read` and `update` subcommands
2. `core/scripts/tree-read.sh` and `core/scripts/tree-update.sh` are thin bash wrappers
3. `tree-read.sh --node root` returns JSON with defaults (`article_count`, `growth_state`, `node_type`)
4. `tree-read.sh --path intelligence` returns plain string path (not JSON)
5. `tree-read.sh --ancestors <any-L2-key>` returns array from node up to root
6. `tree-read.sh --children <L1-node>` returns child nodes matching `_tree.yaml` as JSON array
7. `tree-read.sh --leaves` returns only nodes with empty children lists
8. `tree-read.sh --stats` returns `total_nodes`, `by_depth`, `interior_count`, `leaf_count`
9. `tree-read.sh --child-path intelligence new-topic` returns correct computed path
10. `tree-read.sh --validate` returns `{"valid": true}` on consistent tree
11. `tree-update.sh --set root summary "test"` writes atomically and preserves YAML structure
12. `tree-update.sh --increment <key> article_count` handles missing field (default 0 → 1)
13. `core/config/conventions/tree-retrieval.md` has "Memory Tree Script Access" section
14. `tree-read.sh --validate` returns JSON with `warnings` array alongside `valid` and `errors` (field completeness warnings separate from structural errors)
15. **Runtime**: `tree-update.sh --add-child` with minimal JSON (just key + summary) persists `article_count`, `growth_state`, and `node_type` on the new node (write-time defaults prevent H17/H18 regression)
16. `tree-find-node.sh --text "environment processor" --top 3` returns JSON array with `key`, `score`, `file`, `depth`, `summary`, `node_type`
17. `tree-find-node.sh --text "deployment" --leaf-only --top 1` returns only leaf nodes (no interior)
18. `tree-update.sh --batch` accepts `{"operations":[...]}` on stdin with `set`, `increment`, `add-child`, `remove-child`, and `propagate` ops
19. `tree-update.sh --batch` validates keys before mutation; `add-child` ops create new keys that later ops in the same batch can reference
19a. `tree-update.sh --batch` with `add-child` creates child node with correct depth, parent, file path (same as standalone `--add-child`)
19b. `tree-update.sh --batch` `propagate` ops run AFTER all mutation ops in the same batch
19c. `tree-update.sh --batch` with only `set`/`increment` ops returns plain JSON array (backward compat); with `propagate` returns `{"updated_nodes":[], "propagate":[]}`
19d. `write_tree()` goes through `locked_modify_yaml`, which tries a refused rename up to 10 times with a growing wait (OneDrive sync safety)
20. `tree-propagate.sh <node-key>` returns JSON with `source_node`, `ancestors_updated`, `capability_changes`
21. `tree-propagate.sh root` returns empty `ancestors_updated` (root has no parent)
22. `tree-read.sh --summary` returns compact JSON with `file`, `summary`, `depth`, `capability_level`, `confidence`, `children` per node (no counters, growth_state)
23. `tree-read.sh --summary` total count matches `tree-read.sh --stats` total_nodes
24. `core/scripts/tree_match.py` exists — shared matching module imported by both `tree.py` and `retrieve.py`
25. `tree_match.py` `_compute_match_score` handles `confidence: null` (YAML null → Python None) without crashing
26. `core/config/conventions/tree-retrieval.md` documents Batch Update, Propagate, and Find Node APIs with usage examples
27. All 6 skill files reference `tree-find-node.sh` instead of `Read _tree.yaml` + `find_best_node()` for node lookup
28. All 4 skill files with propagation loops reference `tree-propagate.sh` instead of manual ancestor walk

---

## J. Pipeline Script Access Layer

1. `core/scripts/pipeline.py` exists with one subcommand, `recompute-meta`; the wrappers of item 2 reach the daemon (`/v1/pipeline/*`)
2. 8 shell wrappers exist: `pipeline-read.sh`, `pipeline-add.sh`, `pipeline-update.sh`, `pipeline-update-field.sh`, `pipeline-move.sh`, `pipeline-archive.sh`, `pipeline-recompute-meta.sh`, `pipeline-meta-update.sh`
3. `pipeline-read.sh --counts` returns JSON with 5 stage keys
4. `pipeline-read.sh --accuracy` returns JSON with `total_resolved`, `confirmed`, `corrected`, `accuracy_pct`
5. `pipeline-read.sh --id <known-id>` returns complete record (searches live then archive)
6. `pipeline-read.sh --unreflected` returns only `reflected: false` records at stage `resolved` or `archived`. Archived rows are EXPECTED and dominate the result: g-115-5358 widened the endpoint on purpose, so do not "fix" a failing check by narrowing it back (guard-3758)
7. `pipeline-add.sh` rejects missing required fields (exit non-zero)
8. `pipeline-add.sh` rejects duplicate IDs (exit non-zero)
9. `echo '{"outcome":"CONFIRMED"}' | pipeline-move.sh <id> resolved` atomically merges + moves
10. `pipeline-update-field.sh <id> reflected true` auto-sets `reflected_date`
10b. `pipeline-update-field.sh <id> process_score.dual_classification earned_confirmed` creates nested object (not flat key) — dot-notation parity with experience.py
11. `pipeline-recompute-meta.sh` recomputes counts + accuracy from data (preserves `micro_hypothesis_stats`)
12. `core/config/conventions/pipeline.md` has "Pipeline JSONL Format" section with script API table
13. `CLAUDE.md` references pipeline JSONL files (not `world/pipeline/` directories)
14. No `world/pipeline/` directory references remain in skills: `grep -r "world/pipeline/" .claude/skills/` returns 0
15. **Runtime**: `world/pipeline.jsonl` exists (not `world/pipeline/` directory)
16. **Runtime**: `pipeline-read.sh --counts` stage counts sum matches `wc -l world/pipeline.jsonl` + archive
17. **Runtime**: `pipeline-read.sh --accuracy` `accuracy_pct` matches `confirmed / (confirmed + corrected) * 100`

---

## K. GSD-Inspired Optimizations (Deterministic Scoring, Handoff, Verification, Caching)

### K1. Goal Scoring with Exploration Noise
1. `core/scripts/goal-selector.py` exists with `select` and `blocked` subcommands
2. `core/scripts/goal-selector.sh` is thin bash wrapper that routes subcommands (defaults to `select`)
3. `goal-selector.sh` reads `world/aspirations.jsonl` via JSONL infrastructure
4. `goal-selector.sh` returns JSON array of ranked goals with score breakdowns
5. `goal-selector.sh` implements all 17 deterministic scoring criteria: priority, deadline_urgency, agent_executable, variety_bonus, streak_momentum, novelty_bonus, recurring_urgency, recurring_saturation, reward_history, completion_pressure, tail_bonus, depth_bonus, evidence_backing, deferred_readiness, context_coherence, skill_affinity, directive_boost
5b. `goal-selector.py` reads epsilon from `agents/<agent>/developmental-stage.yaml` and noise_scale from `core/config/developmental-stage.yaml`
5c. `goal-selector.py` output includes `exploration_noise` in breakdown/raw, and `exploration_params` with epsilon/noise_scale/noise_weight
5d. At epsilon=0.19 (mastering), max noise contribution < 0.6
5e. At epsilon=0.85 (exploring), max noise contribution ~2.5
5f. `goal-selector.py` output includes `recurring` boolean field per goal (true if goal.recurring is set)
5g. `goal-selector.py` computes `tail_bonus` per-goal: zero when aspiration `completion_ratio < 0.70`, else `(completion_ratio - 0.70) / remaining * 3.0` (no defensive cap — natural asymptote is ~0.90)
5h. `tail_bonus` appears in every goal's score breakdown with weight read from `meta/goal-selection-strategy.yaml` (default `tail_bonus: 0.8`); single source of truth — no Python-side fallback for this weight
5i. `tail_bonus` reaches its peak on the final straggler of a near-complete aspiration (e.g. 14/15 done → raw 0.70); decreases as `remaining` count grows
6. `aspirations/SKILL.md` Phase 2 calls `goal-selector.sh` instead of LLM-computing scores
6b. `aspirations/SKILL.md` Phase 2 has creative boredom check: if all candidates are recurring, invokes `/create-aspiration from-self` before proceeding with top recurring goal
7. **Runtime**: `goal-selector.sh` scores vary between invocations (exploration noise); deterministic criteria stable

### K2. Enhanced Handoff
8. `aspirations/SKILL.md` Session-End Consolidation Step 9 writes `first_action`, `decisions_locked`, and `session_summary` to handoff.yaml
9. `boot/SKILL.md` Step 0.5 reads `first_action` from handoff.yaml
10. `aspirations/SKILL.md` Phase 2 skips scoring on first iteration when `first_action` is present
11. `decisions_locked` entries have `decision`, `made_session`, `reason` fields
12. `decisions_locked` entries expire after 3 sessions (cleanup logic in consolidation)
13. `core/config/conventions/handoff-working-memory.md` documents handoff schema additions
14. **Runtime**: `agents/<agent>/session/handoff.yaml` contains `first_action` after session-end consolidation
15. **Runtime**: First goal in new session matches `first_action.goal_id` (check journal)

### K3. Unified Verification Field
16. `core/config/aspirations.yaml` goal templates include `verification` field with `outcomes`, `checks`, `preconditions` sub-fields
17. `core/config/world-aspirations-initial.jsonl` and `core/config/agent-aspirations-initial.jsonl` bootstrap goals use `verification` field
18. `core/scripts/aspirations.py` validates `verification` field structure
19. `core/scripts/aspirations.py` accepts legacy `desiredEndState` + `completion_check` (backward compat)
20. `aspirations/SKILL.md` Phase 5 reads `verification.checks` (falls back to `completion_check`)
21. `aspirations/SKILL.md` Phase 2 COLLECT checks `verification.preconditions` alongside `blocked_by`
22. `decompose/SKILL.md` generates `verification` field instead of separate `desiredEndState` + `completion_check`
23. `core/config/conventions/goal-schemas.md` documents `verification` schema
24. **Runtime**: New goals have `verification` field (check aspirations-read.sh --active)
25. **Runtime**: Legacy goals with `completion_check` still pass Phase 5 verification

### K4. Intelligent Retrieval Protocol
26. `aspirations-execute/SKILL.md` Phase 4 reads `_tree.yaml` directly and reasons about relevant nodes
27. `aspirations-execute/SKILL.md` Phase 4 calls `retrieve.sh --supplementary-only` for non-tree stores
28. `aspirations-execute/SKILL.md` Phase 4 evaluates context sufficiency and reads secondary nodes if needed
29. `retrieve.py` supports `--supplementary-only` flag (skips tree node matching, returns empty `tree_nodes`)
29b. `aspirations/SKILL.md` Phase 4 uses `load-execute-protocol.sh` to load protocol digest (not full SKILL.md read)
29c. `core/config/execute-protocol-digest.md` contains complete retrieval Steps 1-5c (the safety-critical content)

### K5. Compatible Goal Batching (Context-Aware)
30. `aspirations/SKILL.md` Phase 2 reads `agents/<agent>/session/context-budget.json` for zone
31. Fresh zone (<40%): batch up to 3 same-category goals (any aspiration), break on first category mismatch
32. Normal zone (40-65%): batch up to 2 same-category + same-aspiration goals
33. Tight zone (>65%): original strict criteria (same category + aspiration + skill + minimal effort)
34. If batch detected: single retrieval, sequential execution, individual Phase 5-8 per goal
35. **Runtime**: After decompose produces sibling goals, journal shows single retrieval for batched goals

### K6. Context Budget Estimator
36. `core/scripts/context-budget-status.py` reads status line JSON from stdin, writes `agents/<agent>/session/context-budget.json`
37. `core/scripts/context-budget-status.sh` is thin bash wrapper
38. `.claude/settings.local.json` has `statusLine` object with `type: "command"` pointing to context-budget-status.sh
39. Budget file has: `used_pct`, `remaining_pct`, `window_size`, `input_tokens`, `zone`, `updated_at`
40. Zone thresholds: fresh (<40%), normal (40-85%), tight (>=85%)
41. `core/scripts/goal-selector.py` WEIGHTS dict includes `context_coherence: 1.0`
42. `core/scripts/goal-selector.py` output includes `context_coherence` in breakdown and raw for each goal
44. `core/scripts/wm.py` TOP_LEVEL_KEYS includes `last_goal_category`; cmd_init and cmd_reset include `last_goal_category: ""`
45. `aspirations-state-update/SKILL.md` Step 3 writes `last_goal_category` via wm-set.sh (ad-hoc callers); on the loop path `iteration-close.sh` `do_state_update` writes it beside `aspiration_touched_last`, skipping "uncategorized"
46. `core/scripts/precompact-checkpoint.py` saves `last_goal_category` in checkpoint
47. **Runtime**: With `last_goal_category` set, same-category goals show context_coherence > 0 in breakdown
48. **Runtime**: Status line output shows `CTX: {pct}% [{zone}]` after each assistant message

---

## L. Context Priming

Context is loaded at boot via `/prime`, which reads all domain-agnostic stores (guardrails,
reasoning bank, beliefs) and category-specific knowledge directly from source scripts.
No intermediate snapshot file is used — `/prime` and `retrieve.sh` read source stores on demand.

1. `aspirations/SKILL.md` Phase 4 uses intelligent retrieval protocol (reads _tree.yaml, selects nodes, calls --supplementary-only)
2. Intelligent retrieval protocol in Phase 4 reads _tree.yaml directly (no separate cache layer needed)

---

## M. Knowledge Freshness System

1. `.claude/rules/knowledge-freshness.md` exists
2. `core/config/memory-pipeline.yaml` has `knowledge_debt` slot type
3. `aspirations/SKILL.md` has Phase 4.5 post-execution reconciliation check
4. `aspirations/SKILL.md` Session-End has Step 2.25 knowledge debt sweep
5. `aspirations/SKILL.md` Handoff schema includes `knowledge_debts_pending`
6. `boot/SKILL.md` loads carried debts in Step 0.5
7. `respond/SKILL.md` has Step 6 user correction encoding
8. `core/config/reflect-modes/outcome-hypothesis-2.md` (read by `/reflect-on-outcome --on-hypothesis`) has Step 8.25 post-reflection reconciliation
9. `replay/SKILL.md` Step 4 (Reconsolidation) has source freshness check (item 5)
10. `core/config/conventions/infrastructure.md` documents `last_update_trigger` types
11. **Runtime**: When an aspiration is completed with skipped goals, all "TBD" entries in referenced knowledge tree nodes are resolved (not left as placeholders)
12. **Runtime**: When an aspiration is completed, knowledge tree nodes referenced by the aspiration have no stale defaults or contradicted status values (e.g., model marked "BLOCKED" when evaluation concluded "NO-GO")

---

## N. Self System

### N1. Self File & Rule
1. `agents/<agent>/self.md` exists with YAML front matter (created, last_updated, last_update_trigger, source)
2. `agents/<agent>/self.md` has non-empty body content (the agent identity description)
3. `.claude/rules/self.md` exists — contains directive to consult agents/<agent>/self.md

### N2. Boot Integration
5. Boot dashboard displays "SELF" section with contents of agents/<agent>/self.md
6. Boot continuation mode (Step 0.5) reads agents/<agent>/self.md in abbreviated flow
8. **Runtime**: Journal boot entry mentions Self

### N3. /create-aspiration Skill
9. `.claude/skills/create-aspiration/SKILL.md` exists
10. `_tree.yaml` has create-aspiration registered under aspirations
11. `_triggers.yaml` has create-aspiration trigger entry
12. **Runtime**: After first boot, aspirations were created via /create-aspiration (not bootstrap copy)

### N4. Self-Driven Aspiration Generation
13. `/aspirations evolve` reads agents/<agent>/self.md before generating aspirations
14. Aspirations loop no-goals fallback invokes /create-aspiration (not inline gap analysis)
15. Aspiration completion triggers /create-aspiration from-self
16. Phase 0 has aspiration health check (active_count < 2 triggers creation)
17. **Runtime**: At least one aspiration's motivation references the Self

### N5. Spark Questions
18. `core/config/spark-questions.yaml` has sq-012 (self_evolution category)
19. `core/config/spark-questions.yaml` has sq-c05 candidate (data_acquisition category)
20. `spark-questions-read.sh --id sq-012` returns sq-012 as active with counters (from `meta/spark-questions.jsonl`)
21. `spark-questions-read.sh --candidates` includes sq-c05 (from `meta/spark-questions.jsonl`)

### N6. Data Acquisition Awareness
22. /create-aspiration from-self Phase B scans tree nodes for unaccessed data sources
23. Entity index consulted for external system references (SSH, cloud services, APIs)
24. **Runtime**: After evolution, check if aspirations exist for known but unaccessed data sources

### N7. Self Maintenance
25. `/respond` directive table includes "Self update" type
26. sq-012 spark action records a Self evolution as a self-evolution.jsonl stub plus the self.md update (post-change notification); it files no pending question (the pre-approval gate was superseded 2026-04-22)
27. agents/<agent>/self.md last_update_trigger tracks all update sources
28. Self survives IDLE/RUNNING transitions; wiped when agent directory is deleted

---

## O. Memex Experience Archive

### O1. Experience Archive Infrastructure
1. `core/scripts/experience.py` exists with `add`, `archive-goal`, `update-field`, `archive-sweep`, `validate`, `meta-update`, `recompute-index` subcommands; the wrappers of item 2 reach the daemon (`/v1/experience/*`)
2. 5 shell wrappers exist: `experience-read.sh`, `experience-add.sh`, `experience-update-field.sh`, `experience-archive.sh`, `experience-meta-update.sh`
3. `core/scripts/init-agent.sh` creates `agents/<agent>/experience/` directory and empty JSONL/JSON files
4. `core/config/knowledge-conventions.md` documents experience archive format (JSONL schema, content files, verbatim anchors, retrieval_stats)
5. `core/config/memory-pipeline.yaml` has experience archival step, `archived_context` slot type, adaptive weight bounds
6. `core/config/conventions/experience.md` has Experience Archive section with ID format, script API, file layout
7. `core/config/architecture-reference.md` lists experience files in Project Structure and Core Systems (moved out of `CLAUDE.md` by g-353-151)

### O2. Experience Script Validation
8. `experience-add.sh` rejects missing required fields (exit non-zero)
9. `experience-add.sh` rejects duplicate IDs (exit non-zero)
10. `experience-read.sh --category <cat>` returns records filtered by category
11. `experience-read.sh --most-retrieved 5` returns top 5 by retrieval_count
12. `experience-update-field.sh <id> retrieval_stats.retrieval_count 1` updates atomically

### O3. Experience-Backed Hypotheses
13. `core/config/hypothesis-conventions.md` has `experience_ref` as optional string field
14. `core/scripts/pipeline.py` accepts `experience_ref` field without validation error
15. `aspirations/SKILL.md` Hypothesis Formation Spark Handler (step 2.5, within Phase 6 spark processing) archives hypothesis context via `experience-add.sh`
16. `aspirations/SKILL.md` Hypothesis Formation Spark Handler sets `experience_ref` on pipeline record
17. `reflect/SKILL.md` Step 1 dereferences `experience_ref` via `experience-read.sh --id`
18. **Runtime**: After hypothesis formation, experience `.md` file exists in `agents/<agent>/experience/`
19. **Runtime**: `pipeline-read.sh --id <id>` shows `experience_ref` field on new records

### O4. Goal Execution Traces
20. `aspirations/SKILL.md` Phase 4.25 archives goal trace via `experience-add.sh`
21. **Runtime**: After goal execution, `agents/<agent>/experience/` has corresponding `.md` file

### O5. Research Archive with Verbatim Anchors
22. `research-topic/SKILL.md` archives full results via `experience-add.sh` with verbatim anchors
23. `research-topic/SKILL.md` adds `experience_refs` to tree node front matter
24. `core/config/knowledge-conventions.md` documents verbatim anchor format
25. **Runtime**: After research, experience record has `verbatim_anchors` with at least 1 anchor

### O6. Experience Retrieval Integration
26. `retrieve.py` loads experiences by category, depth-limited by `EXP_LIMITS` = **shallow 10 / medium 15 / deep 25** (an unrecognised depth falls back to 5). Corrected 2026-09-07 (g-115-3570) — this item read `shallow=3, medium=5, deep=10`, which no longer matches the constant.
27. `retrieve.py` increments experience `retrieval_stats.retrieval_count` on the SELECTED records only (the returned top-N, sorted most-proven-first), not on every record it loads. Suppressed entirely under `--read-only`. On a box that does not hold the agent's runner claim the bump is SKIPPED and recorded in `TELEMETRY_SKIPS` rather than failing the read (g-115-8750) — so an unchanged counter there is not evidence retrieval did not happen. Corrected 2026-09-07 (g-115-3570), previously `on each load`.
29. `aspirations/SKILL.md` Phase 2 COLLECT checks prior experiences via `experience-read.sh --category`
30. `research-topic/SKILL.md` Step 1 checks prior research experiences
31. `reflect/SKILL.md` Step 2 uses verbatim anchors for ABC chain precision
32. `replay/SKILL.md` dereferences experience content during replay
33. **Runtime**: After retrieval, experience records show updated `retrieval_count`

### O7. Indexed Working Memory
34. `core/config/memory-pipeline.yaml` working memory slot schema includes `experience_refs` field
35. `core/config/memory-pipeline.yaml` has `archived_context` slot type
36. `core/config/conventions/handoff-working-memory.md` documents `experience_refs` and `archived_context` in slot schema
37. `aspirations/SKILL.md` writes `experience_refs` on slots when archiving context
38. **Runtime**: Working memory slots reference experience entries via `experience_refs`

### O8. Compression Quality Feedback + Freshness/Curation Signals
39. `reflect/SKILL.md` Step 7.7f updates experience retrieval_stats
40. `replay/SKILL.md` updates experience retrieval_stats
41. `aspirations/SKILL.md` session-end Step 2.6 adjusts encoding weights from utility data
42. `aspirations-execute/SKILL.md` Phase 4.5 reconciliation runs `high-retrieval-nodes.sh` (which reads `experience-read.sh --most-retrieved`) for freshness prioritization, only when a reconciliation branch fires
43. `reflect/SKILL.md` curate-memory checks `experience-read.sh --least-retrieved` for curation candidates
44. **Runtime**: After multiple sessions, experience records show varied retrieval_counts
45. **Runtime**: High-retrieval + aging tree nodes get priority reconciliation (knowledge_debt: HIGH)

### O9. Experience Staleness & Archival
46. `core/config/memory-pipeline.yaml` has `experience_staleness` section with `archive_unused_after_days`, `archive_low_utility_after_days`, `protect_threshold`
47. `experience-archive.sh` sweeps records matching staleness criteria to `agents/<agent>/experience-archive.jsonl`
48. `experience-archive.sh` preserves content `.md` files (only moves JSONL record, not content)
49. `experience-read.sh --id <id>` searches archive after live (archived experiences still dereferenceable)
50. `experience-read.sh --category` excludes archived records (only returns live)
51. `reflect/SKILL.md` curate-memory calls `experience-archive.sh` alongside existing curation
52. `aspirations/SKILL.md` session-end consolidation calls `experience-archive.sh`
53. **Runtime**: Retrieval updates `last_retrieved` on experience records (retrieval strengthening)
54. **Runtime**: After 30+ days, unretrieved experiences are moved to archive JSONL

### O10. Cross-System Integration
55. `verify-learning/SKILL.md` Step 2 references "sections A through V"
56. `respond/SKILL.md` creates `user_correction` experience on user corrections
57. No orphan experiences: every JSONL record has corresponding `.md` file at `content_path`
58. Experience refs valid: every `experience_ref` in pipeline records points to existing experience
59. Retrieval data does NOT drive SPLIT/SPROUT — tree structure operations remain governed by article_count/body size criteria only

---

## P. Credentials & User Goals

### P1. Environment Infrastructure
1. `.env.example` exists at repo root with key entries
2. `core/scripts/env-read.sh` and `core/scripts/env.py` exist and are executable
3. `env-read.sh status` returns valid JSON array (one entry per registered key)
4. `env-read.sh missing` returns JSON array (empty if all credentials present)

### P2. Credential Detection During Boot
5. Boot Phase -0.5 runs during full boot (first `/start`)
6. Boot Step 0.5 step 1d runs during every auto-continuation
7. For each key returned by `env-read.sh missing`: a corresponding user goal exists with `participants: [user]`
8. User goals have `verification.checks` with `type: command_check` and `command: "bash core/scripts/env-read.sh has {KEY}"`
9. **Runtime**: After boot with missing credentials, `aspirations-read.sh --active` shows user goals for each missing key

### P3. Auto-Completion
10. Boot Step 0 sub-step 3 (full boot) and Step 0.5 step 1e (auto-continuation) check user credential goals
11. When `env-read.sh has <KEY>` returns exit 0, the corresponding user goal is marked completed
12. **Runtime**: After adding a credential to `.env.local`, next boot auto-completes the goal

### P4. Session-End Recap
13. Aspirations session-end Step 8.7 recaps pending user goals in visible banner
14. Handoff.yaml includes `user_goals_pending` with count and goal list
15. Boot Step 0.5 step 1c reports user goals from handoff on resume

### P5. Security
16. No credential values (from `env-read.sh value`) appear in any file under `world/`, `<agent>/`, or `meta/`
17. No credential values appear in `agents/<agent>/journal/` entries
18. No credential values appear in `agents/<agent>/session/handoff.yaml`

---

## Q. Work Discovery (Goal Sprouting)

### Q1. Spark Question Infrastructure
1. `core/config/spark-questions.yaml` has sq-013 in seed_questions (category: work_discovery)
2. `core/config/spark-questions.yaml` has sq-013 in initial_state with zeroed counters
3. `core/config/spark-questions.yaml` max_active_questions >= 13
4. `spark-questions-read.sh --id sq-013` returns sq-013 with status: active (from `meta/spark-questions.jsonl`)

### Q2. Spark Handlers
5. `aspirations/SKILL.md` has sq-013 handler section ("Work Discovery Spark Handler")
6. `aspirations/SKILL.md` has sq-007 handler section ("Aspiration Generation Spark Handler")
7. sq-013 handler step 2 has three-tier routing: current aspiration → other active → `/create-aspiration`
8. sq-013 handler step 2c skips to step 9 (log + increment) — `/create-aspiration` handles its own goals
9. sq-013 handler adds goals via aspirations-add-goal.sh, the gated single-goal writer (never the aspirations-update.sh whole-aspiration form)
10. sq-013 handler discovery types include `fix` and `capability_gap` (not just requirement/dependency/follow-up/opportunity)
11. sq-007 handler invokes /create-aspiration from-self
12. Both handlers log via evolution-log-append.sh

### Q3. Runtime
13. **Runtime**: After goal completion, `spark-questions-read.sh --id sq-013` shows incremented times_asked
14. **Runtime**: When sq-013 fires, new goal appears in aspirations-read.sh --active with discovered_by field
15. **Runtime**: sq-013 can route discovered work to a DIFFERENT aspiration (not just current)
16. **Runtime**: Journal entry mentions work discovery spark when it fires

---

## R. Recurring Goals & Maintain Aspiration

### R1. Recurring Goal Infrastructure (Scripts)
1. `core/scripts/goal-selector.py` has `hours_since()` helper handling both `YYYY-MM-DD` and `YYYY-MM-DDTHH:MM:SS`
2. `core/scripts/_recurring_due.py` has `get_interval_hours()` with `remind_days * 24` fallback; `goal-selector.py` and the daemon's claim import it
3. `core/scripts/goal-selector.py` `collect_candidates()` uses `interval_hours`/`hours_since` for recurring time gate
4. `core/scripts/goal-selector.py` `score_goal()` `recurring_urgency` is log-scaled and capped: `min(urgency_base + log2(1 + overdue_ratio) * urgency_log_scale, urgency_max)`, the three values from `recurring` in `core/config/aspirations.yaml` (1.5, 1.5, 4.0)
4b. `core/scripts/goal-selector.py` `score_goal()` `recurring_saturation` penalizes recurring goals when recent completions are recurring-heavy: `-(recurring_ratio * 4.0)` with weight 0.8
5. `core/scripts/aspirations.py` `validate_goal()` accepts `interval_hours` (positive int) and `recurring` (bool)

### R2. Recurring Goal Lifecycle (Skill)
6. `aspirations/SKILL.md` Phase 0 recurring check uses `interval_hours` with `remind_days * 24` fallback
7. `aspirations/SKILL.md` Phase 5 writes full ISO timestamp (`YYYY-MM-DDTHH:MM:SS`) to `lastAchievedAt` on recurring goal completion
8. `aspirations/SKILL.md` Phase 5 updates `currentStreak` and `longestStreak` on recurring completion — resets streak to 1 when overdue by > `streak_mult` x interval (`recurring.streak_mult` in `core/config/aspirations.yaml`)
9. `aspirations/SKILL.md` Phase 7 skips "aspiration fully complete" for aspirations where ANY goals are recurring (mixed or all-recurring)
10. `aspirations/SKILL.md` `complete <goal-id>` documents `--permanent` flag (sets `recurring: false`)
11. `aspirations/SKILL.md` Goal Selection Algorithm COLLECT references `interval_hours`
12. `aspirations/SKILL.md` Goal Selection Algorithm SCORE `recurring_urgency` uses normalized overdue ratio (capped at 5.0)

### R3. Maintain Aspiration (Golden Source)
13. `core/config/aspirations.yaml` has `recurring` goal template with `interval_hours` field
14. `core/config/world-aspirations-initial.jsonl` has asp-001 (Explore and Learn)
15. `core/config/agent-aspirations-initial.jsonl` has asp-001 (Maintain Agent Health) with recurring goals using correct `interval_hours`, `priority`, and `recurring: true` fields
16. Each recurring goal has: `recurring: true`, `interval_hours: N`, `lastAchievedAt: null`, full `verification` block. g-001-01 has precondition requiring prior non-recurring goal execution.

### R4. Bootstrap Seeding
18. `core/scripts/init-world.sh` copies `core/config/world-aspirations-initial.jsonl` to `world/aspirations.jsonl` then runs `recompute-all-progress`
19. `core/scripts/init-agent.sh` copies `core/config/agent-aspirations-initial.jsonl` to `agents/<agent>/aspirations.jsonl` (plus onboarding for subsequent agents)
20. Boot doesn't duplicate-create aspirations that already exist from init scripts

### R5. Schema & Conventions
20. `core/config/conventions/goal-schemas.md` has "Recurring Goal Fields" section documenting `interval_hours`, deprecated `remind_days`
21. `core/config/conventions/goal-schemas.md` documents `lastAchievedAt` uses full ISO 8601 timestamps (`YYYY-MM-DDTHH:MM:SS`)
22. `boot/SKILL.md` recurring goals table shows interval, last done, next due
22a. `core/config/conventions/goal-schemas.md` documents streak reset on missed intervals (streak_mult threshold)

### R6. Runtime
23. **Runtime**: `goal-selector.sh` correctly gates a recurring goal with `interval_hours: 4` (recently completed goal not in candidates)
24. **Runtime**: After completing a recurring goal, `lastAchievedAt` contains a full timestamp (not just date)
25. **Runtime**: `agent-aspirations-read.sh --active` shows asp-001 with recurring goals
26. **Runtime**: Setting `recurring: false` via `aspirations-update-goal.sh` permanently stops the goal
27. **Runtime**: Aspirations with ANY recurring goals skip Phase 7 completion review (not just all-recurring)
28. **Runtime**: After completing a recurring goal that was overdue by > `streak_mult` x interval (`recurring.streak_mult` in `core/config/aspirations.yaml`), `currentStreak` is 1 (not incremented)
29. **Runtime**: `recurring_urgency` raw score never exceeds `recurring.urgency_max` (4.0) in goal-selector.sh output
30. **Runtime**: g-001-01 is skipped on first boot iteration when no non-recurring goals have been executed

### R9. Recurring Goal Data-Layer Guards
31. `aspirations.py` `cmd_update_goal()` blocks `status=completed` on goals with `recurring: true` (exit 1)
32. The daemon's `complete()` (`mind_api/src/endpoints/aspirations_write.py`) blocks archival of aspirations containing any `recurring: true` goals (400 `recurring_goals_present`, unless `--force`)
33. The daemon's `retire()` blocks retirement of aspirations containing any `recurring: true` goals (400 `recurring_goals_present`, unless `--force`)
34. The daemon's `archive_sweep()` auto-recovers aspirations with recurring goals: resets status to `active`, resets corrupted recurring goals to `pending`
35. `aspirations.py` `recompute_progress()` excludes recurring goals from `completed_goals` and `total_goals` counts; tracks `recurring_goals` separately
36. `aspirations.py` `--summary` output shows `+ N recurring` suffix for aspirations with recurring goals
37. **Runtime**: `aspirations-update-goal.sh g-XXX status completed` on a recurring goal exits 1 with BLOCKED message
38. **Runtime**: `aspirations-complete.sh asp-XXX` on aspiration with recurring goals exits 1 with BLOCKED message
39. **Runtime**: `aspirations-complete.sh asp-XXX --force` succeeds (escape hatch works)
40. **Runtime**: `aspirations-read.sh --summary` shows `(0/0 goals + N recurring)` for all-recurring aspirations

### R10. Premature-Archival Guards
41. `aspirations.py` `find_unfinished_goals()` returns non-recurring goals whose status is not in `{completed, skipped, expired, decomposed}`
42. The daemon's `complete()` (`mind_api/src/endpoints/aspirations_write.py`) blocks archival when `_find_unfinished_goals()` returns non-empty (400 `unfinished_goals_present`, unless `--force`)
43. The daemon's `retire()` returns a RETIREMENT NOTE warning when unfinished goals exist, and turns them `skipped` (does not block)
44. The daemon's `archive_sweep()` recovers completed aspirations with unfinished non-recurring goals: resets status to `active`, recomputes progress
45. The daemon's `archive_sweep()` does NOT recover retired aspirations with unfinished goals (retirement = intentional abandonment): it turns those goals `skipped` and archives
46. **Runtime**: `aspirations-complete.sh asp-XXX` on aspiration with pending/in-progress/blocked goals exits 1 with BLOCKED message listing unfinished goals
47. **Runtime**: `aspirations-complete.sh asp-XXX --force` succeeds despite unfinished goals (escape hatch works)
48. **Runtime**: `aspirations-retire.sh asp-XXX` on aspiration with unfinished goals succeeds with RETIREMENT NOTE on stderr
49. **Runtime**: `aspirations-complete.sh asp-XXX` succeeds when all non-recurring goals are completed/skipped/expired/decomposed

### R7. Deferred Goal Infrastructure
31. `core/scripts/goal-selector.py` `collect_candidates()` filters goals where `now < deferred_until`
32. `core/scripts/goal-selector.py` `score_goal()` `deferred_readiness` gives +1.5 raw (×0.6 weight) when deferred goal becomes due
33. `core/scripts/aspirations.py` `validate_goal()` accepts `deferred_until` (ISO 8601 timestamp or null) and `defer_reason` (string or null)
34. `core/config/conventions/goal-schemas.md` has "Deferred Goal Fields" section
35. `core/config/aspirations.yaml` `_common_fields` includes `deferred_until: null` and `defer_reason: null`
36. `aspirations/SKILL.md` COLLECT references `deferred_until` time gate
37. `aspirations/SKILL.md` SCORE includes `deferred_readiness` criterion
38. **Runtime**: `goal-selector.sh` correctly filters a goal with `deferred_until` in the future (not in candidates)
39. **Runtime**: `goal-selector.sh` includes a formerly-deferred goal after timestamp passes (with deferred_readiness bonus)
40. **Runtime**: `deferred_until` persists after goal execution (not cleared)
41. `core/scripts/aspirations.py` `cmd_update_goal()` comment warns: use "null" not "" to clear date fields (empty string passes update but fails validate_goal)

### R8. Decision Validity Checking (world_claim differential expiry)
42. `core/config/conventions/handoff-working-memory.md` documents `kind` ("strategy"|"world_claim") and `evidence_strength` ("weak"|"moderate"|"strong") fields
43. `boot/SKILL.md` Step 0.5.3 calls `handoff-resume.sh`, whose `split_decisions` expires a weak world_claim after 1 session and a moderate one after 2 (pinned by `test_handoff_resume.py`)
44. `aspirations-consolidate/SKILL.md` Step 9 has classification instruction for `kind` and `evidence_strength`
45. `core/config/reflect-maintain-modes/curate-aspirations.md` (the Aspirations mode of `reflect-maintain`) Step 1 has criterion 1e (orphaned deferral — defer_reason not backed by active decision)
46. `core/config/reflect-maintain-modes/curate-aspirations.md` (the Aspirations mode of `reflect-maintain`) Step 2 UNBLOCK decision covers orphaned deferrals (clear deferred_until + defer_reason)
47. **Runtime**: Weak world_claim in handoff.yaml expires after 1 session (not 3)
48. **Runtime**: Boot clears goal deferred_until/defer_reason when invalidating the supporting decision
49. All `decisions_locked` entries have `kind` field — no entries without it (no fallback, single source of truth)

---

## S. Phase 4.2 Post-Execution Domain Steps

### S1. Domain Convention Infrastructure
1. `.claude/skills/aspirations-execute/SKILL.md` contains Phase 4.2 section between Phase 4.1 and Phase 4.25
2. Phase 4.2 loads domain convention via `load-conventions.sh post-execution`
3. Phase 4.2 gracefully skips when no domain convention exists (fresh agent)
4. Phase 4.5 references `external_changes` from Phase 4.2 (not assumed)

### S2. Domain-Agnostic Cognitive Core
5. Base skill files contain no domain-specific terms from `agents/<agent>/self.md` — verify by grepping key domain nouns from Self against `.claude/skills/*/SKILL.md`
6. `.claude/rules/*.md` files contain no domain-specific terms — verify by grepping key domain nouns
7. Convention files (`core/config/conventions/*.md`) use generic examples, not domain-specific ones
8. `core/config/verification-checklist-domain-specific.md` is a template (domain checks live in `world/verification-checklist.md`)
9. `core/scripts/infra-health.py` has no hardcoded component names or probe functions — components come from `agents/<agent>/infra-health.yaml`, probes from `world/scripts/probe-{name}.sh`
10. `core/scripts/init-agent.sh` creates `infra-health.yaml` with `components: {}` (empty, not domain-specific)
11. `core/scripts/guardrail-check.py` `INFRASTRUCTURE_KEYWORDS` contains only generic terms (no domain product names)
12. `core/scripts/guardrail-check.py` `extract_action_hint()` uses no auto-prefix magic — paths in guardrail text are used directly
13. `.env.example` has only section headers, no domain-specific credential entries (agent registers keys via `env.py register`)
14. `.gitignore` forged skill entries match `world/forged-skills.yaml` (no orphan entries after reset)
15. `boot/SKILL.md` discovers L1 tree nodes dynamically from `_tree.yaml` (no hardcoded filenames)
16. `CLAUDE.md` names no domain-specific forged skills (its Available Skills table was removed by g-353-151; the harness lists skills each turn)

### S3. Domain Convention Content
_(Domain-specific items live in `world/verification-checklist.md`, seeded from `core/config/verification-checklist-domain-specific.md` on init)_

---

## U. Communication Obligations

### U1. Scoring System
1. `core/scripts/goal-selector.py` recurring_urgency formula has 1.5 baseline when due
2. `core/scripts/goal-selector.py` treats `lastAchievedAt: null` as due (never-completed = needs doing)
3. `core/scripts/goal-selector.py` uses `>=` not `>` for interval comparison
4. `aspirations/SKILL.md` Goal Selection Algorithm documents the 1.5 baseline formula
5. `core/config/agent-aspirations-initial.jsonl` asp-001 includes g-001-04 (Generate progress report) at HIGH priority with interval_hours: 4
5b. Bootstrap g-001-04 `skill` = `/agent-completion-report` (core framework skill)
5c. Domain-specific wrappers (e.g., email delivery) are forged at runtime and override g-001-04 skill field

### U4. Runtime
11. **Runtime**: `goal-selector.sh` output shows g-001-04 with recurring_urgency raw >= 1.5 when due
12. **Runtime**: g-001-04 scores competitively with HIGH domain goals when due (score >= 7.0)
13. **Runtime**: After 4+ hours of operation, g-001-04 has been selected and executed at least once

---

## V. Script-Accessed JSONL Stores (Reasoning Bank, Guardrails, Pattern Signatures, Spark Questions, Journal)

### V1. Reasoning Bank + Guardrails Script Infrastructure
1. `core/scripts/reasoning-bank.py` exists as a library, with no subcommands; the wrappers of item 2 reach the daemon (`/v1/rb/read`, `/v1/guard/read`, `/v1/store/*`)
2. 8 shell wrappers exist: `reasoning-bank-read.sh`, `reasoning-bank-add.sh`, `reasoning-bank-update-field.sh`, `reasoning-bank-increment.sh`, `guardrails-read.sh`, `guardrails-add.sh`, `guardrails-update-field.sh`, `guardrails-increment.sh`
3. `reasoning-bank-read.sh --summary` returns one-liner per record
4. `reasoning-bank-read.sh --active` returns only status=active records
5. `reasoning-bank-increment.sh <id> utilization.retrieval_count` increments counter AND recomputes `utilization_score = times_helpful / max(retrieval_count, 1)`
6. `guardrails-read.sh --active` returns only status=active guardrails
7. `guardrails-increment.sh <id> utilization.retrieval_count` increments counter AND recomputes utilization_score
8. Validation: `echo '{"id":"rb-test"}' | reasoning-bank-add.sh` exits non-zero (missing required fields)
9. Validation: duplicate ID rejection on add (exit non-zero)
10. All utilization objects have 7 fields: retrieval_count, last_retrieved, times_helpful, times_noise, times_active, times_skipped, utilization_score
10b. `guardrails-read.sh --summary` returns one-liner per guardrail (not empty output)
11. No `world/knowledge/reasoning-bank/` directory exists (old YAML format deleted)

### V2. Pattern Signatures Script Infrastructure
12. `core/scripts/pattern-signatures.py` exists with `record-outcome` and `migrate-yaml` subcommands; the wrappers of item 13 reach the daemon (`/v1/pattern-signatures/*`, `/v1/store/*`)
13. 6 shell wrappers exist: `pattern-signatures-read.sh`, `pattern-signatures-add.sh`, `pattern-signatures-update.sh`, `pattern-signatures-update-field.sh`, `pattern-signatures-record-outcome.sh`, `pattern-signatures-set-status.sh`
14. `pattern-signatures-read.sh --summary` returns one-liner per record with accuracy stats
15. `pattern-signatures-record-outcome.sh <id> CONFIRMED` atomically increments total+confirmed, recomputes `accuracy = confirmed / total`
16. `pattern-signatures-record-outcome.sh <id> CORRECTED` increments total only, recomputes accuracy
17. Accuracy is NEVER trusted from input — always recomputed by `normalize_record()`
18. `pattern-signatures-update.sh <id>` rejects stdin JSON with mismatched ID (data integrity guard)
19. No `world/knowledge/patterns/pattern-signatures.yaml` exists (old YAML format deleted)

### V3. Spark Questions Script Infrastructure
20. `core/scripts/spark-questions.py` exists with `increment`, `promote`, `migrate-yaml` subcommands; the wrappers of item 21 reach the daemon (`/v1/spark-questions/*`, `/v1/store/*`)
21. 6 shell wrappers exist: `spark-questions-read.sh`, `spark-questions-add.sh`, `spark-questions-update-field.sh`, `spark-questions-increment.sh`, `spark-questions-retire.sh`, `spark-questions-promote.sh`
22. `spark-questions-read.sh --active` returns only type=question, status=active records
23. `spark-questions-read.sh --candidates` returns only type=candidate records
24. `spark-questions-increment.sh <id> times_asked` atomically increments AND recomputes `yield_rate = sparks_generated / max(times_asked, 1)`
25. `spark-questions-promote.sh <candidate-id> <new-sq-id>` converts candidate to active question with zeroed counters
26. Yield rate is NEVER trusted from input — always recomputed by `normalize_record()`
27. Both question (sq-NNN) and candidate (sq-cNN) records coexist in same JSONL, distinguished by `type` field
28. No `meta/spark-questions.yaml` exists (old YAML format deleted)

### V4. Journal Script Infrastructure
29. No `core/scripts/journal.py` exists: the wrappers of item 30 reach the daemon (`/v1/journal/read`, `/v1/store/*`)
30. 4 shell wrappers exist: `journal-read.sh`, `journal-add.sh`, `journal-update.sh`, `journal-merge.sh`
31. `journal-read.sh --meta` returns computed metadata: total_sessions, last_updated, date_range (always derived from data)
32. `journal-read.sh --latest` returns highest session number record
33. `journal-read.sh --recent 5` returns last 5 sessions sorted by session number descending
34. `echo '{"goals_completed":["g-test"],"key_events":["test"]}' | journal-merge.sh <N>` union-merges goals_completed/tags, always-appends key_events
35. `journal-add.sh` auto-increments session number and auto-sets date if not provided
36. `journal-update.sh <N>` rejects stdin JSON with mismatched session number (data integrity guard)
37. No `agents/<agent>/journal/_index.yaml` exists (old YAML format deleted)

### V5. Experiential Index (experience.py integration)
38. `core/scripts/experience.py` has `recompute-index` subcommand
39. `experience-recompute-index.sh` wrapper exists
40. `experience-recompute-index.sh` reads both live and archive pipeline JSONL, aggregates by category
41. Output: writes `agents/<agent>/experiential-index.yaml` (human-readable YAML) + prints JSON to stdout
42. `agents/<agent>/experiential-index.yaml` lives at top-level <agent>/ (not world/knowledge/patterns/)

### V6. Init Bootstrap
43. `core/scripts/init-world.sh` creates empty JSONL files: `world/reasoning-bank.jsonl`, `world/guardrails.jsonl`; `core/scripts/init-agent.sh` creates `agents/<agent>/journal.jsonl`
44. `core/scripts/init-meta.sh` converts spark-questions to `meta/spark-questions.jsonl`; `core/scripts/init-world.sh` converts pattern-signatures to `world/pattern-signatures.jsonl` from config YAML initial_state via `migrate-yaml` subcommands
45. `core/scripts/init-agent.sh` creates `agents/<agent>/experiential-index.yaml` at top-level (not patterns/ subdirectory)
46. `core/scripts/init-world.sh` does NOT create `world/knowledge/reasoning-bank/` directory (old format)

### V7. Runtime
47. **Runtime**: `world/reasoning-bank.jsonl` has records after `/reflect` OR Phase 6.5 immediate learning
48. **Runtime**: `world/guardrails.jsonl` has records after `/reflect` OR Phase 6.5 immediate learning
49. **Runtime**: `world/pattern-signatures.jsonl` has records with updated accuracy after `/reflect` or `/replay`
50. **Runtime**: `meta/spark-questions.jsonl` shows incrementing `times_asked` counters after goal completions
51. **Runtime**: `agents/<agent>/journal.jsonl` has one record per session with accumulated goals/events/tags
52. **Runtime**: No direct JSONL file reads/edits by the LLM — all access through scripts
53. All 7 JSONL scripts use `ensure_ascii=True` in `write_jsonl`, `append_jsonl`, and `write_json` functions (prevents Windows shell mojibake from creating unreadable surrogates): `grep -c "ensure_ascii=True" core/scripts/aspirations.py core/scripts/pipeline.py core/scripts/experience.py core/scripts/reasoning-bank.py core/scripts/pattern-signatures.py core/scripts/spark-questions.py core/scripts/retrieve.py` — each file returns >= 2

---

## W. Context Priming (/prime)

### W1. Infrastructure
1. `.claude/skills/prime/SKILL.md` exists with `user-invocable: false` (internal skill)
2. `_tree.yaml` registers prime with `type: system`, `parent: null`, `user-invocable: false`
3. `_triggers.yaml` has boot trigger entry that calls prime
4. Boot SKILL.md has Step 2.7 (full boot: `invoke /prime`) and Step 8.5 (continuation: `invoke /prime --category {goal_category}`)
5. Boot chaining section lists `/prime`
6. `.claude/skills/prime/SKILL.md` describes Prime as called by boot (the CLAUDE.md Internal Skills table was removed by g-353-151)
7. CLAUDE.md has NO "Utility Commands" section — prime is internal-only

### W2. Invocation
8. **Runtime**: Boot Step 2.7 invokes `/prime` during full boot (after snapshot, before dashboard)
9. **Runtime**: Boot Step 8.5 invokes `/prime --category {goal_category}` during auto-continuation
10. **Runtime**: Prime loads Self, guardrails, reasoning bank, beliefs, and category-specific tree nodes
11. **Runtime**: Prime output includes PRIMED summary banner with domain counts
12. **Runtime**: `/prime` with UNINITIALIZED state (no agent-state file) outputs "Nothing to prime" and stops

---

## X. Immediate Learning & Progress Self-Healing

### X1. Phase 6.5 Immediate Learning
1. `aspirations/SKILL.md` has Phase 6.5 between Phase 6 (spark check) and Phase 7 (aspiration check)
2. Phase 6.5 runs after every goal execution (no effort gate — all goals get immediate learning)
3. Phase 6.5 creates reasoning bank entries via `reasoning-bank-add.sh` (not direct JSONL edit)
4. Phase 6.5 creates guardrails via `guardrails-add.sh` (not direct JSONL edit)
5. Phase 6.5 comment distinguishes execution-time learning from `/reflect`'s hypothesis-resolution learning
6. Phase 6.5 has forge awareness block: detects recurring manual procedures that should be skills
7. Phase 6.5 forge awareness registers/increments gaps in `agents/<agent>/skill-gaps.yaml`, checks forge criteria, creates forge goals via `aspirations-add-goal.sh`
8. Phase 6.5 forge awareness has `gap.status == "forged"` guard (prevents re-forging already-forged skills; in `core/config/spark-forge-digest.md`, which the skill reads on demand)

### X2. Batch-Micro Actionable Discoveries
6. `reflect/SKILL.md` batch-micro has Step 6 (Actionable Work Check) before Step 7 (Return Batch Result)
7. Step 6 checks for concentrated surprises (3+ in one category) and overconfident misses (2+ in one category)
8. `batch_micro_result` includes `actionable_discoveries` field (empty list if none)
9. `aspirations/SKILL.md` consolidation Step 0 handles `actionable_discoveries` after batch-micro returns
10. Consolidation routes discoveries using same logic as sq-013 handler step 2

### X3. Progress Self-Healing
11. `core/scripts/aspirations.py` has `recompute_progress()` helper — always derives progress from goals array
12. `recompute_progress()` is called in `cmd_update_goal`, and its daemon twin `_recompute_progress()` (`mind_api/src/endpoints/aspirations_write.py`) in `add`, `add_goal`, `update_goal`, `update_goal_fields` and `complete_by`
13. The daemon's `complete` and `complete_intent` call it when an intent block turns goals `superseded`; `retire` does not (turning open goals `skipped` changes neither count)
14. `aspirations-read.sh --summary` progress counts always match actual goal counts

### X4. Runtime
15. **Runtime**: After goal execution, Phase 6.5 MAY create rb/guardrail entries (not guaranteed — only when insight is clear)
16. **Runtime**: After batch-micro with 3+ surprises in one category, consolidation creates goals for the gap
17. **Runtime**: `aspirations-read.sh --summary` total_goals matches `len(goals)` on every aspiration (self-healed on any write)

---

## Y. Single Source of Truth Architecture (No Baseline)

### Y1. No Baseline
1. `baseline/` directory does NOT exist
2. `core/scripts/deploy-baseline.sh` does NOT exist
3. `.claude/rules/golden-copy-sync.md` does NOT exist
4. `.gitignore` does NOT list `.claude/` or `CLAUDE.md` (they are committed to git)
5. No file in the repo contains the string `baseline/` (except historical journal entries in `<agent>/`)
6. `.claude/` and `CLAUDE.md` are tracked by git (not untracked `??`)

### Y2. Static Framework Registries
7. `.claude/skills/_tree.yaml` has NO entries with `forged: true` — base skills only
8. `.claude/skills/_tree.yaml` config section has NO `forged_skills` or `retired_skills` fields
9. `.claude/skills/_triggers.yaml` has NO forged skill trigger entries
10. Both files have comments stating they are static framework — never modified during RUNNING state

### Y3. Forged Skills in <agent>/
11. `world/forged-skills.yaml` exists (created by `init-world.sh` on first boot)
12. Every `.claude/skills/` directory NOT registered in `_tree.yaml` has a matching entry in `world/forged-skills.yaml`
13. `forge-skill/SKILL.md` writes to `world/forged-skills.yaml` (NOT `_tree.yaml` or `_triggers.yaml`)
14. `forge-skill/SKILL.md` contains "Do NOT touch `_tree.yaml` or `_triggers.yaml`"

### Y4. Framework Protection (settings.json)
16. `.claude/settings.json` has deny rules for every base skill directory (Edit + Write)
17. `.claude/settings.json` has deny rules for `_tree.yaml` and `_triggers.yaml`
18. `.claude/settings.json` has deny rules for `.claude/rules/*`, `core/config/*`, `core/scripts/*`, `CLAUDE.md`
19. Agent CAN create new `.claude/skills/{new-name}/` directories (forging) — not blocked by deny rules
20. **Runtime**: Agent attempting to edit a base skill gets a permission prompt (denied by default)

---

## Y. Forge-Skill Autonomous Wiring

### Y1. Bottom-Up Entry Points (Q6, Phase 6.5, Phase 9.2)
1. `reflect/SKILL.md` Q6 has forge criteria check after gap registration (threshold + value + developmental gate)
2. `reflect/SKILL.md` Q6 has `gap.status == "forged"` guard before forge criteria check
3. `reflect/SKILL.md` Q6 has dedup check: search active goals for gap ID before creating forge goal
4. `reflect/SKILL.md` Q6 routes forge goals using same three-tier routing as sq-013 (current → matching → create-aspiration)
5. `reflect/SKILL.md` Q6 logs forge-ready event via `evolution-log-append.sh` with `trigger_reason: reflect-q6-gap-detection`
6. `aspirations/SKILL.md` Phase 9.2 evolve has explicit per-gap loop: `For EACH gap where status != "forged"`
7. `aspirations/SKILL.md` Phase 9.2 invokes `/forge-skill check` for integrity audit before gap → goal creation
8. `aspirations/SKILL.md` Phase 9.2 has same forge criteria, dedup, and routing as Q6

### Y2. Consistency
9. All three entry points (Q6, Phase 6.5, Phase 9.2) use identical forge criteria: `times_encountered >= forge_threshold AND estimated_value >= "medium" AND developmental stage >= EXPLOIT`
10. All three entry points check `gap.status != "forged"` before creating goals
11. All three entry points check for existing forge goals before creating duplicates
12. All three entry points have distinct `trigger_reason` values for traceability

### Y3. User-Initiated Forge Path (4th Entry Point)
13. `/respond` Step 5 "Skill creation request" directive creates goals with `skill: "/forge-skill"` (top-down user entry into forge pipeline)
14. `/respond` registers new gaps in `meta/skill-gaps.yaml` when no matching gap exists (same inline pattern as Phase 6.5)
15. Generic "make a skill" (no specifics) routes to `/forge-skill list` (informational, no side effects)

### Y4. Misroute Guard (aspirations-execute)
16. `aspirations-execute/SKILL.md` has misroute guard before `result = invoke goal.skill with goal.args`
17. Misroute guard fires ONLY when `goal.skill is null` AND title matches skill-creation pattern
18. Misroute guard re-routes to `/forge-skill list` (safe fallback — no gap-id needed)
19. Misroute guard pattern is narrow: `(forge|create.*skill|make.*skill|skill.*creation)` — avoids false positives on Investigation/Idea/Unblock goals

### Y5. Runtime
20. **Runtime**: After a gap reaches `forge_threshold` encounters, `aspirations-read.sh --active` shows a forge goal with `skill: /forge-skill`
21. **Runtime**: Already-forged gaps (`status: forged` in `agents/<agent>/skill-gaps.yaml`) do NOT generate new forge goals
22. **Runtime**: `evolution-log-append.sh` entries include `forge-ready` events with source entry point identified
23. **Runtime**: User says "make a skill for X" → goal created with `skill: "/forge-skill"` (not `skill: null`)

---

## Z. HTN Goal Decomposition Wiring

### Z1. Phase 3 Compound Detection
1. `aspirations/SKILL.md` Phase 3 has 6 compound detection criteria inline (from `/decompose` Step 3)
2. Phase 3 criteria: "and" in title, requires discovery, depends on findings, vague verbs, 2+ skills, effort > 1 session
3. Phase 3 invokes `/decompose goal.id` when compound criteria match
4. Phase 3 `continue` is CONDITIONAL on `goal.status == "decomposed"` (prevents infinite loop on heuristic false positives)
5. Phase 3 comment explains the else case: heuristic false positive → fall through to Phase 4
6. No undefined function calls: `is_compound()` does NOT appear anywhere in aspirations/SKILL.md

### Z2. /decompose Skill Completeness
7. `decompose/SKILL.md` has 5-point primitiveness test (Step 2) and 6-point compound detection (Step 3)
8. `decompose/SKILL.md` sets parent goal status to `"decomposed"` (Step 6)
9. `decompose/SKILL.md` adds sub-goals to aspiration via `aspirations-add-goal.sh` (Step 6)
10. `core/scripts/goal-selector.py` treats `"decomposed"` as terminal status (same as `"completed"`)
11. `core/scripts/aspirations.py` has `"decomposed"` in `VALID_GOAL_STATUSES`

### Z3. Runtime
12. **Runtime**: Compound goals show status `"decomposed"` after Phase 3 + `/decompose` runs
13. **Runtime**: Sub-goals appear in `aspirations-read.sh --active` with `parent_goal` and `blocked_by` fields
14. **Runtime**: `goal-selector.sh` does NOT return decomposed goals (they are terminal)

---

## AA. Stale Blocker Prevention

### AA1. Script Infrastructure
1. `core/scripts/aspirations.py` has `_clear_stale_blockers(items, archived_goal_ids)` helper
2. The daemon's `complete()` and `complete_intent()` (`mind_api/src/endpoints/aspirations_write.py`) call its twin `_clear_stale_blockers_inline` after `items.pop(idx)` and before the live file is written
3. The daemon's `retire()` calls `_clear_stale_blockers_inline` after `items.pop(idx)` and before the live file is written
4. The daemon's `archive_sweep()` collects goal IDs from ALL aspirations being archived, calls `_clear_stale_blockers_inline` on remaining

### AA2. Runtime
5. **Runtime**: After `aspirations-complete.sh <asp-id>`, no remaining active goals have `blocked_by` referencing goals from the archived aspiration
6. **Runtime**: Cross-aspiration `blocked_by` references (e.g., g-170-06 blocked by g-168-06) are cleaned when the blocking aspiration is archived

---

## AC. Participant Naming (owner → user)

1. `grep -ri "owner" core/config/ .claude/skills/ .claude/rules/ CLAUDE.md core/scripts/goal-selector.py` returns 0 matches (excluding "authoritative owner" data-controller usage)
2. `core/scripts/goal-selector.py` participant check uses `["user"]` not `["owner"]`
3. `core/config/aspirations.yaml` has `user_action:` goal template (not `owner_action:`)
4. `core/config/profile.yaml` has `surface_user_goals` (not `surface_owner_goals`)
5. User notification skill (if forged) uses `user` naming, not `owner`
6. `world/forged-skills.yaml` entries use `user` naming, not `owner`
7. `aspirations-read.sh --active` contains zero "owner" references
8. `core/config/conventions/handoff-working-memory.md` documents `user_goals_pending` in handoff schema

## AD. Autonomous Loop Discipline

1. `aspirations/SKILL.md` Phase 10b contains "NEVER STOP, NEVER ASK" directive — no `stop_condition_met` pseudocode
2. `aspirations/SKILL.md` Stop Conditions section lists only 2 conditions: agent-state changed, critical error. "Session turn limit" is NOT listed.
3. `aspirations/SKILL.md` Phase 2.5 contains "Token cost and wall-clock time are NOT reasons to defer or skip"
4. `CLAUDE.md` Autonomous Loop Rules contains "NEVER STOP for context concerns"
5. `CLAUDE.md` Autonomous Loop Rules contains "NEVER defer or skip goals because of token cost"
6. `agents/<agent>/session/stop-loop` does NOT exist (stale stop signals must be cleaned up)
6b. `boot/SKILL.md` Step 0.5 clears stop-loop in BOTH paths (handoff AND non-handoff) via `session-signal-clear.sh stop-loop`
7. `grep -c "stop_condition_met" .claude/skills/aspirations/SKILL.md` returns 0
8. `CLAUDE.md` Autonomous Loop Rules prohibits ALL forms of asking — tool, plain text, options, and waiting
9. `aspirations/SKILL.md` Stop Conditions lists "Wanting to ask a question" as NOT a stop condition
10. `aspirations-execute/SKILL.md` contains "Execution Autonomy Rule" section with decision-logging pattern
11. `.claude/rules/self.md` contains "Decision Authority" section — manager framing, act-then-log
12. `CLAUDE.md` Skill Invocation Rules contains "No blocking on user input in RUNNING state" (not just AskUserQuestion tool)
13. `session-signal-set.sh stop-loop` exits non-zero when state=RUNNING and counter < 4
14. `.claude/rules/stop-hook-compliance.md` exists and prohibits manual stop-loop
15. `stop-hook.sh` Tier 1-3 message contains "Do NOT set stop-loop"
16. `.claude/settings.json` has `"Stop"` key in `hooks` object referencing `stop-hook.sh` (global, not skill-scoped — skill-scoped hooks don't fire between loop iterations)
17. `stop-hook.sh` contains reverse-lookup fallback: scans `*/session/running-session-id` for exact SID match when `.active-agent-$SID` is missing — `grep -q 'running-session-id' core/scripts/stop-hook.sh`
18. `stop-hook.sh` cleanup loop checks `running-session-id` existence before deleting `.active-agent-*` files — never deletes bindings for running agents
19. `session-save-id.sh` does NOT contain fallback agent resolution outside the breadcrumb mechanism (guard-117: SessionStart fires for all sessions, not just compactions — adding fallbacks here corrupts running-session-id on new-window sessions)

## AE. No-Fallback Philosophy

1. `guardrails-read.sh --id guard-001` rule contains "no graceful degradation"
2. `guardrails-read.sh --id guard-001` trigger_condition covers knowledge authoring (not just code)
3. `agents/<agent>/self.md` contains no-fallback philosophy content _(domain-specific Self content checks moved to `core/config/verification-checklist-domain-specific.md`)_
4. `grep -ri "graceful degradation" world/knowledge/` returns 0 matches that endorse fallbacks (only matches in negation context like "not graceful degradation" are acceptable)
5. `guardrails-read.sh --id guard-013` exists with category "execution-discipline" and rule containing "Execute, don't just report"

## AG. Email Notification System

### AG1. Notification Intent Language
5. `aspirations/SKILL.md` has "Aspiration Update Notification (MANDATORY)" section using generic intent language
6. `create-aspiration/SKILL.md` Step 8.5 notifies user on aspiration creation using generic intent language
7. `decompose/SKILL.md` Step 6 item 8 notifies user on sub-goal addition using generic intent language
8. `forge-skill/SKILL.md` Step 8 notifies user on skill creation using generic intent language

### AG4. Domain Decoupling
25. No core skill contains domain-specific notification script names or email addresses — grep returns zero matches across aspirations, create-aspiration, decompose, forge-skill, aspirations-execute

---

## AH. Team-Based Research Delegation

### AH1. Framework Config
1. `core/config/aspirations.yaml` has `max_concurrent_goals: 3` in framework section
2. `core/config/aspirations.yaml` `modifiable:` section has `max_concurrent_goals: {min: 1, max: 3, default: 3}`
3. Config comment says "Max concurrent goals per iteration (primary + parallel)" — NOT "dispatched to sub-agents"

### AH2. Aspirations Skill Phases
4. `aspirations/SKILL.md` has Phase 2.6 (Pre-Fetch Context for Upcoming Goals) between Phase 2.5b and Phase 3
5. Phase 2.6 says "team agents are research assistants, not executors"
6. Phase 2.6 limits prefetch goals to `max_concurrent_goals - 1`
7. Phase 2.6 checks "g has a research/analysis phase that can run independently"
8. `aspirations-execute/SKILL.md` Phase 4 has `Team-Based Research Delegation` section
9. Phase 4 says "Never use bare sub-agents (Agent tool without team_name)"
10. Phase 4 dispatch uses `TeamCreate` + `Agent(team_name=...)` — NOT bare `Agent(...)`
11. Worker prompt uses `build-agent-context.sh` to inject context as data — NOT "invoke /prime"
12. Worker prompt says "Do NOT write or edit ANY files" and "Do NOT invoke skills"
13. Workers MUST NOT invoke skills, write files, or call state-mutating scripts
14. Host executes goals with enriched context from agent findings
15. No `invoke goal.skill` inside team agent prompts
16. Apply Pre-Fetched Research section is positioned AFTER Phase 9.7, BEFORE Phase 10
17. Results section executes each goal with enriched context (invoke goal.skill with args + findings)
18. Results section runs Phase 4.1 through Phase 9 per goal (full cycle)
19. Results section includes team shutdown after processing
20. Phase 10b has "team agents" discovery note (host stays productive while agents work)

### AH3. Tool Access
21. `CLAUDE.md` Tool Access section lists `TeamCreate, SendMessage` alongside existing tools

### AH4. Consistency
22. `grep -c "sub-agent" .claude/skills/aspirations-execute/SKILL.md` returns exactly 1 match (the "Never use bare sub-agents" warning — this is correct)
23. No bare `Agent(...)` calls (without `team_name`) appear in the delegation sections
24. Delegation is opt-in: Phase 2.6 says "IF host chooses to pre-fetch" — not mandatory

---

## AI. Skill Decomposition (Sub-Skill Architecture)

Verifies the aspirations and reflect skills were correctly decomposed into orchestrator/router + sub-skills.

### AI1. Aspirations Sub-Skills Exist

1. `aspirations/SKILL.md` is the orchestrator (should be ~900 lines, NOT 1800+)
2. `aspirations-execute/SKILL.md` exists with `parent-skill: aspirations` and `user-invocable: false`
3. `aspirations-spark/SKILL.md` exists with `parent-skill: aspirations` and `user-invocable: false`
4. `aspirations-state-update/SKILL.md` exists with `parent-skill: aspirations` and `user-invocable: false`
5. `aspirations-consolidate/SKILL.md` exists with `parent-skill: aspirations` and `user-invocable: false`
6. `aspirations-evolve/SKILL.md` exists with `parent-skill: aspirations` and `user-invocable: false`

### AI2. Reflect Sub-Skills Exist

7. `reflect/SKILL.md` is the router (should be ~140 lines, NOT 1400+)
8. `reflect-on-outcome/SKILL.md` exists with `parent-skill: reflect` and `user-invocable: false`
9. `reflect-on-self/SKILL.md` exists with `parent-skill: reflect` and `user-invocable: false`
10. `reflect-maintain/SKILL.md` exists with `parent-skill: reflect` and `user-invocable: false`
13. `reflect-tree-update/SKILL.md` exists with `parent-skill: reflect` and `user-invocable: false`

### AI3. Invoke Stubs in Orchestrators

14. `aspirations/SKILL.md` contains `aspirations-execute` reference (Phase 4 invoke)
15. `aspirations/SKILL.md` contains `aspirations-spark` reference (Phase 6 invoke)
16. `aspirations/SKILL.md` contains `aspirations-state-update` reference (Phase 8 invoke)
17. `aspirations/SKILL.md` contains `aspirations-consolidate` reference (Session-End invoke)
18. `aspirations/SKILL.md` contains `aspirations-evolve` reference (evolve invoke)
19. `reflect/SKILL.md` contains `reflect-on-outcome` reference (--on-hypothesis dispatch)
20. `reflect/SKILL.md` contains `reflect-on-outcome` reference (--on-execution dispatch)
21. `reflect/SKILL.md` contains `reflect-on-outcome` reference (--batch-micro dispatch)
22. `reflect/SKILL.md` contains `reflect-on-self` reference (--extract-patterns dispatch)
23. `reflect/SKILL.md` contains `reflect-on-self` reference (--calibration-check dispatch)
24. `reflect/SKILL.md` contains `reflect-maintain` reference (--curate-memory dispatch)
25. `reflect/SKILL.md` contains `reflect-maintain` reference (--curate-aspirations dispatch)
26. `reflect/SKILL.md` contains `reflect-tree-update` reference (Integration Points)

### AI3b. Merged Skill Structure (mode sections present)

27. `reflect-on-outcome/SKILL.md` routes exactly 3 modes (Hypothesis, Execution, Batch Micro) to their files in `core/config/reflect-modes/` (`outcome-hypothesis-1.md` + `outcome-hypothesis-2.md`, `outcome-execution.md`, `outcome-batch-micro.md`)
28. `reflect-on-self/SKILL.md` has exactly 2 `## Mode:` sections (Extract Patterns, Calibration)
29. `reflect-maintain/SKILL.md` has exactly 2 `## Mode:` sections (Curate Memory, Curate Aspirations), each pointing to its file in `core/config/reflect-maintain-modes/`
30. Each `## Mode:` section header name matches the router's `Mode:` dispatch name exactly

### AI4. Settings Deny List

31. `.claude/settings.json` has Edit+Write deny for all 9 sub-skills: aspirations-execute, aspirations-spark, aspirations-consolidate, aspirations-evolve, aspirations-state-update, reflect-on-outcome, reflect-on-self, reflect-maintain, reflect-tree-update

### AI5. Keyword Coverage (No Dropped Steps)

32. All phase markers (Phase 0 through Phase 11) appear across aspirations skill files
33. All critical script calls (aspirations-update-goal.sh, aspirations-add-goal.sh, retrieve.sh, experience-add.sh, pipeline-add.sh, tree-update.sh, goal-selector.sh, journal-add.sh, evolution-log-append.sh, spark-questions-read.sh) appear across aspirations skill files
34. All reflect step markers (Step 0.5 through Step 9) appear across reflect skill files
35. All reflect concepts (ABC Chain, Differentiated Extraction, Contrastive Extraction, Pattern Signatures, Belief Registry, Context Gap Analysis, Decay Model, Propagate Upward) appear across reflect skill files

### AI6. Cross-References Updated

30. (retired by g-353-151: the `CLAUDE.md` Internal Skills table was removed — the harness lists every skill each turn)
31. `core/config/architecture-reference.md` chaining map includes sub-skill hierarchy under `/aspirations loop` and `/reflect`
32. No orphaned "see section below" or "defined below" references in `aspirations/SKILL.md`

## AJ. Error Response Protocol

Verifies the agent confronts infrastructure errors instead of retreating to self-contained tasks.

### AJ1. Phase 4.1 Guardrail Consultation + Error Response Protocol

1. Phase 4.1 consults guardrails after ANY infrastructure goal — success or failure, NOT local/tooling errors
2. Step 4.1-pre uses `guardrail-check.sh --context infrastructure --outcome <succeeded|failed|any> --phase post-execution` for deterministic matching (succeeded = the goal's primary action worked; failed = it did not; any = match both)
3. Step 4.1-pre is generic — specific checks (e.g., domain error scripts) live in guardrails, not hardcoded in the skill
4. `guardrail_found_issues` initialized BEFORE the `IF involved_infrastructure:` block (not inside it)
5. Protocol fires when: guardrail found issues OR goal failed + infrastructure
6. Step 4.1a skips sleep when guardrail already confirmed error emails exist
7. End-of-protocol has TWO exit paths: failed goals revert to pending + continue; successful goals with guardrail issues fall through to Phase 4.25+ for normal completion
8. Step 4.1b (CASCADE DETECTION) sorts emails by timestamp ascending, identifies root cause
9. Step 4.1c determines severity: confirmed_infrastructure, explicit_failure, or soft_failure
10. Steps 4.1d-e execute when severity is confirmed or explicit: 4.1d TRY FIX INLINE, 4.1e CREATE BLOCKER (only if fix failed, gated by `fixed_inline` flag)

### AJ2. Scripts Exist and Work

7. `core/scripts/aspirations-add-goal.sh` exists and adds a goal to an existing aspiration
8. The daemon's `/v1/aspirations/add-goal` (`mind_api/src/endpoints/aspirations_write.py`) validates goal JSON and auto-assigns ID
11b. `core/scripts/guardrail-check.sh` exists and `core/scripts/guardrail-check.py` implements matching
11c. `guardrail-check.sh --context infrastructure --outcome succeeded --phase post-execution` returns guard-016, guard-017
11d. `guardrail-check.sh --context any --phase pre-selection` returns guard-011, guard-014, guard-017
11e. `guardrail-check.sh --context infrastructure --outcome failed --phase post-execution` returns guard-011, guard-014, guard-015, guard-016, guard-017, guard-018
11f. `guardrail-check.py` imports `reasoning-bank.py` for all JSONL I/O (no duplicated read/write code)

### AJ3. Cognitive Primitive Goal Properties

12. Unblocking goals (from CREATE_BLOCKER) have `priority: HIGH`, title starts with "Unblock:"
13. Investigation goals have `priority: MEDIUM`, title starts with "Investigate:"
14. Idea goals have `priority: MEDIUM`, title starts with "Idea:"
15. All three types have `skill: null` and include relevant context in description
16. Dedup: before creating any goal type, check for existing goals with similar title. Update existing rather than duplicating

### AJ4. Behavioral Verification

17. Agent NEVER says "self-contained design task, no infrastructure needed" when unresolved errors exist
18. `.claude/rules/error-response.md` exists and states the blocker-centric imperative with three cognitive primitives and guardrail-driven enforcement
19. `core/config/conventions/aspirations.md` documents `aspirations-add-goal.sh` in the Aspiration Script-Based Access table
20. `core/config/conventions/infrastructure.md` documents infrastructure check scripts in the relevant sections
21. guard-016 exists with category "error-response" and rule about checking error emails before deferring
21b. guard-017 exists with category "error-response" — post-infrastructure email check (success or failure) + pre-selection sweep
21c. rb-014 exists with category "error-response" — superficial success lesson

### AJ5. Cascade Detection & Deferral Gate

22. When multiple error emails exist, sorted by timestamp ascending (oldest first)
23. Earliest email identified as root cause
24. Unblocking goal (from CREATE_BLOCKER) title references failure reason; optional investigation goal references root cause
25. CREATE_BLOCKER diagnostic_context includes cascade chain; unblocking goal description includes what was tried
26. Owner alert includes blocker info, unblocking goal ID, and cascade chain when detected
27. **Runtime**: Agent NEVER defers a goal due to timeout/hang without first checking for infrastructure errors
28. **Runtime**: Agent NEVER rationalizes a failure without first checking error emails
29. **Runtime**: Agent checks error emails after SUCCESSFUL infrastructure goals, not just failures (guard-017 enforcement)

### AJ6. Pre-Selection Guardrail Check (Phase 0.5a)

30. Phase 0.5a exists in aspirations/SKILL.md between Phase 0.5 and Phase 0.5b
31. Phase 0.5a uses `guardrail-check.sh --context any --phase pre-selection` for deterministic matching
32. Phase 0.5a is generic — no domain-specific content in the skill pseudocode
33. **Runtime**: Error emails are checked before every goal selection (via the always-run `inbox-alert-age-check` lane, Phase 0.5b.1b; Phase 0.5a counts the matched rules and runs only the infra streak report)

---

## AK. Retrieval Quality (Multi-Strategy Matching)

Verifies the improved retrieval pipeline returns relevant nodes via multiple matching channels.

### AK1. Retrieval Accuracy

3. All goals in `aspirations.jsonl` have a non-null `category` (`uncategorized` when nobody named one)
4. Multi-category query works: `retrieve.sh --category "<cat1>,<cat2>" --depth shallow` returns nodes from both categories

### AK2. Output Fields

5. Tree nodes in `retrieve.sh` output include `match_channel` (how the node was matched) and `match_score` (numeric relevance)
6. `retrieve.sh` output meta section includes `retrieval_channels` listing which strategies contributed results
7. `core/config/knowledge-conventions.md` documents Strategy 4 (concept matching), sibling inclusion, match-quality scoring, multi-category support, and new output fields

### AK3. Category System

8. No code guesses a goal's category from its text: `mind_api/tests/test_runtime_aspirations_pipeline.py` `test_goal_without_a_category_is_stored_as_uncategorized` passes
9. `goal-selector.py` `_resolve_category` uses goal.category first, then the first aspiration tag, then `uncategorized`
10. `create-aspiration/SKILL.md` Step 4b includes a `category` field and names `category-resolve.sh` as the check of the label
11. `core/config/aspirations.yaml` `_common_fields` includes `category: null` field

### AK4. Invocation Coverage

12. `aspirations/SKILL.md` Phase 2.5 metacognitive assessment runs without separate pre-fetch (Phase 4 intelligent retrieval handles all context)
13. `decompose/SKILL.md` has Step 3.5 calling `retrieve.sh` for goal category before decomposing
14. `aspirations-spark/SKILL.md` Phase 6.5 checks existing reasoning-bank/guardrails by category before creating new entries
15. `core/config/spark-handlers/sq-009.md` (the sq-009 handler) calls `retrieve.sh` + pipeline-read before forming hypotheses
16. `aspirations-evolve/SKILL.md` gap analysis calls `retrieve.sh --category intelligence` (NOT `root` — root has no file/content)

## AM. Intelligent Retrieval Protocol

Verifies Phase 4 uses LLM-driven retrieval instead of mechanical depth-based retrieval.

### AM1. Script Changes

1. `retrieve.py` accepts `--supplementary-only` flag (skips tree node matching, returns empty `tree_nodes`)
2. `retrieve.py` `DEPTH_LIMITS` are all 50 (no differentiation between shallow/medium/deep)
3. `retrieve.py` `EXP_LIMITS` are all 25 (no differentiation between shallow/medium/deep)
4. `retrieve.py` always includes `.md` content (no `include_content` conditional)
5. `retrieve.py` `--depth` parameter accepted but deprecated (all levels equivalent)

### AM2. Skill Pseudocode

6. `aspirations-execute/SKILL.md` Phase 4 reads tree via `load-tree-summary.sh` (Step 1), convention-style cached
7. `aspirations-execute/SKILL.md` Phase 4 calls `retrieve.sh --supplementary-only` (Step 4)
8. `execute-protocol-digest.md` Step 4's `execute-retrieve.sh` call bumps `retrieval_count` on Step 3's loaded nodes in one `tree-retrieval-bump.sh` call
9. `aspirations-execute/SKILL.md` has no references to `retrieval-cache.yaml`, `cache_hit`, or `depth_map`
10. `aspirations/SKILL.md` Phase 2.25 loads tree summary via `load-tree-summary.sh` for goal selection context (convention-style cached, context for Phase 2.5's rules)
11. `aspirations/SKILL.md` effort_level values are `full`, `standard`, `skip` only (no `light`)
12. `aspirations/SKILL.md` Phase 6 spark check has no effort_level gate (all goals get sparks)
13. `aspirations-spark/SKILL.md` Phase 6.5 has no `effort_level == "light"` skip condition

### AM3. Cleanup Verification

14. No `.md` files in repo contain `retrieval-cache`, `cache_hit`, `depth_map`, or `"light"` as effort level
15. `boot/SKILL.md` whitelist does not include `retrieval-cache.yaml`
16. `core/config/architecture-reference.md` references `intelligent retrieval` (not `retrieval cache`)

### AM4. Observability

17. `aspirations-execute/SKILL.md` emits `▸ Intelligent retrieval: scanning knowledge tree...` before Step 1
18. `core/config/execute-protocol-digest.md` emits `▸ Tree nodes: {keys} ({N} loaded)` after Step 3 listing loaded node keys
19. `aspirations-execute/SKILL.md` emits `▸ Supplementary: {N} reasoning, {N} guardrails, {N} patterns, {N} experiences` after Step 4
20. `core/config/status-output.md` Context Retrieval section matches the intelligent retrieval output format
21. **Runtime**: Phase 4 execution produces visible `▸ Intelligent retrieval:` and `▸ Tree nodes:` lines in agent output

### AM5. Retrieval Manifest & Utilization Enforcement

22. `aspirations-execute/SKILL.md` Step 5b writes durable retrieval manifest to `working-memory.yaml → slots.active_context.retrieval_manifest`
23. Retrieval manifest includes: `goal_id`, `goal_title`, `tree_nodes_loaded`, `supplementary_counts`, `deliberation` (active_items + skipped_items), `utilization_pending: true`
24. `aspirations-execute/SKILL.md` Step 5c outputs `▸ Retrieval influence:` line articulating how retrieved knowledge informs execution
25. `aspirations-execute/SKILL.md` Phase 4.26 reads the durable manifest (not transient LLM state) for utilization feedback
26. `aspirations-execute/SKILL.md` Phase 4.26 unconditionally clears `utilization_pending: false` for ALL outcomes (not just productive)
27. `aspirations-execute/SKILL.md` Phase 4.25 experience archive includes `retrieval_audit` field (manifest_present, nodes_count, active_count, skipped_count, utilization_fired, influence)
28. `aspirations/SKILL.md` Phase 9.5b (Retrieval Gate) runs for ALL outcomes — forces retroactive retrieval or utilization feedback if skipped
29. `core/config/status-output.md` has `▸ Retrieval manifest:`, `▸ Retrieval influence:`, and `▸ Utilization feedback:` output formats
30. **Runtime**: After goal execution, `▸ Retrieval manifest:` and `▸ Utilization feedback:` lines appear in output
31. **Runtime**: After several sessions, `guardrails-read.sh --active` shows `times_helpful > 0` on at least some items

---

## AL. Verify Before Assuming (Infrastructure Health)

Verifies the agent always probes infrastructure before declaring it unavailable.

### AL1. Rule & Script Infrastructure

1. `.claude/rules/verify-before-assuming.md` exists with verification imperative
2. `core/scripts/infra-health.sh` exists as thin bash wrapper
3. `core/scripts/infra-health.py` exists with `check`, `check-all`, `status`, `stale` subcommands
4. `agents/<agent>/infra-health.yaml` created by `init-agent.sh` with all components initialized to null

### AL2. Integration Points

5. Phase 2.5b blocker gate probes infrastructure via `infra-health.sh check` before accepting a blocker
6. Phase 0.5b checks `infra-health.yaml` last_success for success-based blocker clearing
7. Phase 0.5b ACTIVE REPROBING probes every iteration while blocker exists (not once per session — cost of staying blocked >> cost of repeated probes)
8. Domain convention `world/conventions/post-execution.md` Step 1 records infrastructure health after successful infrastructure goals
9. `core/config/conventions/infrastructure.md` documents Infrastructure Health Tracking section with script table and schema

### AL4. Behavioral Verification

13. **Runtime**: Agent never declares a component unreachable without a preceding failed probe command in the same session
14. **Runtime**: Agent never declares "infrastructure unavailable" without `infra-health.sh check` output showing failure
15. **Runtime**: Stale blockers are re-probed before being accepted (Phase 0.5b active reprobe every iteration + Phase 2.5b gate)
17. **Runtime**: Blockers with `last_success=null` are probed every iteration, not carried forward indefinitely
18. **Runtime**: A blocker caused by missing credentials is cleared when credentials are added and probe succeeds

### AL5. Auto-Recovery Probes

21. Auto-recovery does NOT apply to remote infrastructure components (no local fix)

---

## AN. Hybrid Skill Architecture (agent-completion-report + backlog-report)

Verifies the hybrid skill pattern: user-invocable AND agent-callable. Currently two hybrid skills:
`/agent-completion-report` (core) and `/backlog-report` (core). Domain-specific wrappers (e.g., email delivery) are forged at runtime.

### AN1. Hybrid Skill Category

1. `.claude/skills/agent-completion-report/SKILL.md` has `user-invocable: true` in frontmatter
2. `CLAUDE.md` Skill Invocation Rules has "Hybrid skills" bullet listing `/agent-completion-report` AND `/backlog-report`
3. `CLAUDE.md` User Control Commands table includes `/agent-completion-report` and `/backlog-report` with `ANY` valid-from
4. `CLAUDE.md` Enforcement Rule 1 has explicit exception: both ARE agent-callable
5. `CLAUDE.md` User Control Commands table marks both "*(agent-callable)*" (the "also" wording went with g-353-151)
6. `.claude/skills/_triggers.yaml` has comment noting `/agent-completion-report` is agent-callable
7. Neither `/agent-completion-report` nor `/backlog-report` is in the "MUST NOT invoke" enumerated list (enforcement rule 1)
7b. `/backlog-report` is NOT in the Internal Skills table (it's hybrid, not agent-only)
7c. `.claude/skills/backlog-report/SKILL.md` has `user-invocable: true` in frontmatter
7d. `_tree.yaml` has `backlog-report` with `user-invocable: true` and `model_invocable: true`

### AN2. Timer Ownership

8. `/agent-completion-report` Phase 5 always sets `lastAchievedAt` (report window advances)
9. `/agent-completion-report` Phase 5 sets `status completed` ONLY when called by user directly
10. Domain-specific wrappers (if forged) set `status completed` only after successful delivery

### AN3. Domain Decoupling

11. `/agent-completion-report` contains NO domain-specific script calls, credential checks, or delivery references — pure framework scripts only
12. Domain-specific delivery wrappers live in forged registry, deleted when agent directory is removed

### AN4. Blocked Goals Section

13. `/agent-completion-report` Phase 2 Step 9 calls `goal-selector.sh blocked` (single source of truth — no inline chain-walking)
14. `/agent-completion-report` Phase 3 has "Blocked" section between "Active Work" and "Needs Attention" — omitted when 0 blocked
15. `trace_root_bottleneck()` stop conditions cover ALL 7 goal statuses: pending→READY/INFRA/DEFERRED/NEEDS USER, in-progress→IN PROGRESS, blocked→BLOCKED (status), skipped/expired→DEAD END (completed/decomposed in done_ids, never reached); a goal with a `collect_blocked` entry reports THAT entry's cause (`_blocked_cause`), so it never reads READY to its downstream (`test_goal_selector_root_bottleneck_agreement.py`)
16. `cmd_blocked()` reads `known_blockers` from working-memory for INFRA classification — empty known_blockers → all roots show as READY (fail-open)

### AN5. Message Board Section

17. `/agent-completion-report` Phase 2 Step 10 reads all 4 channels via `board-read.sh --json`
18. Board section omitted entirely when all channels have zero messages
19. Duration calculation: `ceil((now_epoch - since_epoch) / 3600)` hours, passed to `--since`
20. Lifetime report (since=null) reads all messages (no `--since` flag)
21. Empty/missing board directory handled gracefully (no error)
22. Max 10 messages per channel, with "... and N earlier" overflow note

### AN8. Report Persistence (reports/ archive abolished — file-model normalization)

23. `/agent-completion-report` Phase 4 writes `agents/<agent>/COMPLETION-REPORT.md` (the single latest-pointer report, overwritten each cycle; git history is the permanent archive)
24. `/agent-completion-report` Phase 4 does NOT write a timestamped archive under `agents/<agent>/reports/` — that directory was abolished by the file-model normalization (see `core/config/conventions/temp-store.md`)
25. `/agent-completion-report` Phase 4 saves the delta baseline to `agents/<agent>/session/last-outcome-snapshot.yaml` (machine-local; NOT under `reports/`)
25a. `/agent-completion-report` Phase 4 contains NO deletion commands (no `rm`, `xargs rm`, `unlink`, `find ... -delete`)
25b. `/agent-completion-report` Phase 4 does NOT recreate a `reports/` directory (no `mkdir -p agents/<agent>/reports`) — the L1 allowlist gate denies writes there

### AN6. Backlog Report Behavior

26. `/backlog-report` SKILL.md writes to `agents/<agent>/BACKLOG.md` (not repo root)
27. `core/scripts/backlog-report.py` `gather()` reads only through framework scripts + pending-questions-read.sh (no direct JSONL reads)
28. `backlog-report.py` `build()`: null `lastAchievedAt` treated as infinitely overdue (never-completed recurring goals)
29. `backlog-report.py` `build()`: null/missing `resolves_no_earlier_than` treated as testable (no time gate)
30. The terminal summary `backlog-report.sh` prints includes the absolute path to `agents/<agent>/BACKLOG.md`
31. `/backlog-report` mutates NO JSONL, NO state files — only writes `agents/<agent>/BACKLOG.md`
32. `/backlog-report` has NO timer mechanism (unlike `/agent-completion-report` which updates g-001-04)

### AN7. Runtime

33. **Runtime**: User runs `/agent-completion-report` → console report displayed, g-001-04 `lastAchievedAt` updated
34. **Runtime**: `/agent-completion-report` shows "Blocked" section with root bottlenecks when dependency-blocked goals exist
35. **Runtime**: After 4h of RUNNING, g-001-04 selected → `/agent-completion-report` fires (or forged delivery wrapper if exists)
36. **Runtime**: If delivery wrapper fails, g-001-04 is NOT marked completed (retried next cycle)
37. **Runtime**: User runs `/backlog-report` → `agents/<agent>/BACKLOG.md` written, terminal summary displayed with full file path
38. **Runtime**: `/backlog-report` shows "Hypotheses Ready to Test" section only for hypotheses past their `resolves_no_earlier_than` date

---

## AO. Blocked Goals Diagnostics (goal-selector.sh blocked + /open-questions)

Verifies the `goal-selector.sh blocked` subcommand and `/open-questions` blocked goals section.

### AO1. Script Infrastructure

1. `core/scripts/goal-selector.py` has `collect_blocked()` function (inverse of `collect_candidates()`)
2. `core/scripts/goal-selector.py` has `cmd_blocked()` subcommand registered in `main()`
3. `core/scripts/goal-selector.sh` defaults to `select` when called with no arguments (backward compat)
4. `goal-selector.sh blocked` returns JSON with `blocked_goals`, `by_reason`, `summary` keys
5. `by_reason` always has all 5 keys: `infrastructure`, `dependency`, `deferred`, `hypothesis_gate`, `explicit_status` — even when empty
6. `by_reason.dependency` always has `head_count` and `downstream_count` fields
7. `collect_blocked()` check order is: explicit_status → infrastructure → dependency → deferred → hypothesis_gate (order matters for chain compression)

### AO2. Mutual Exclusivity

8. No goal appears in both `goal-selector.sh select` and `goal-selector.sh blocked` output
9. Goals excluded from both: user-only (`participants: ["user"]`), recurring not-yet-due, aspiration-cooldown
10. `total_active_goals` counts all non-terminal goals (pending + blocked + in-progress) including user-only

### AO3. Chain Compression & Root Bottleneck Tracing

11. Dependency-blocked goals have `chain_position`: `"head"` or `"downstream"`
12. A goal is `"head"` if none of its unmet deps are themselves dependency-blocked
13. Cross-aspiration dependencies work correctly (goal IDs are globally unique)
14. Infrastructure-blocked goals are NOT in `dep_blocked_ids` — downstream goals depending on them are correctly classified as `"head"`
15. `bottlenecks` array sorted by `downstream_count` descending
16. Each bottleneck entry has: `goal_id`, `title`, `aspiration_id`, `cause`, `downstream_count`, `downstream_ids`, `affected_aspirations`
17. `trace_root_bottleneck()` handles cycles (returns `CYCLE`), missing goals (returns `UNKNOWN`), all 7 statuses
18. Each `blocked_goals` entry has `root_bottleneck` field with `goal_id` and `cause`
19. `/agent-completion-report`, `/open-questions`, `/backlog-report` all use `goal-selector.sh blocked` (single source of truth)

### AO4. Skill Integration

20. `/open-questions/SKILL.md` Phase 3.5 calls `goal-selector.sh blocked`
21. `/open-questions/SKILL.md` Phase 4 groups blocked goals by reason (infrastructure, dependency, deferred, hypothesis_gate, explicit_status)
22. Dependency section shows only HEAD goals with downstream count summary
23. Summary line includes blocked goals count

### AO5. Runtime

24. **Runtime**: `goal-selector.sh blocked` output lists expected blocked goals with correct reasons and `bottlenecks` array
25. **Runtime**: `goal-selector.sh` (no args) still returns scored candidates (backward compat)
26. **Runtime**: User runs `/open-questions` → blocked goals section appears with grouped display

---

## AQ. Blocker-Centric Error Response

### AQ1. CREATE_BLOCKER Protocol
1. aspirations-execute has CREATE_BLOCKER protocol defined (between Phase 4.0 and Phase 4.1)
2. Protocol creates BOTH blocker entry AND unblocking goal atomically
3. Blocker entry has `unblocking_goal` field linking to the goal ID
4. Unblocking goal has `priority: HIGH` and descriptive title starting with "Unblock:"
5. Protocol is invoked by Phase 4.0, Phase 4.1e, AND Phase 0.5a (single source of truth)

### AQ2. Phase 4.0 Fast-Path (with Recovery Attempt)
6. aspirations-execute has Phase 4.0 BEFORE Phase 4.1
7. Phase 4.0 handles INFRASTRUCTURE_UNAVAILABLE and RESOURCE_BLOCKED markers
8. Phase 4.0 attempts ONE recovery via `infra-health.sh check` (which has auto-recovery probes for known components) before blocking
9. Phase 4.0 retries the skill once if recovery succeeds; blocks only if retry also fails or no component mapping exists
9b. Phase 4.0 `retry_attempted` guard prevents infinite retry loops — do not remove

### AQ3. Phase 4.1 Redesign
10. Phase 4.1 no longer has Step 4.1e (CREATE INVESTIGATION GOAL) — eliminated
11. Phase 4.1d is TRY FIX (was 4.1h ASAP, moved before blocker creation)
12. Phase 4.1e is CREATE BLOCKER (only if inline fix failed)
13. Alert and cascade are inside CREATE_BLOCKER, not separate steps

### AQ4. Structured Markers
14. Domain-specific forged skills (if present) use structured markers at SKIP points
16. Skill Failure Return Contract says MUST (not SHOULD)

### AQ5. Blocker Resolution
17. Phase 0.5b checks unblocking_goal completion as PRIMARY resolution path
18. Phase 0.5b still checks (`blocker-escalation-due.sh --resolve`): user goal completion, `no_probe_expiry_hours` expiry, infra-health success
19. known_blockers schema has: type, unblocking_goal, diagnostic_context fields

### AQ6. Cognitive Primitives (Three Types)
20. aspirations-execute has "Cognitive Primitives (Always Available)" section before Phase 4
21. Section documents all three types: Unblock (HIGH), Investigate (MEDIUM), Idea (MEDIUM)
22. Unblocking goals created ONLY via CREATE_BLOCKER (never manually)
23. Investigation + Idea goals created ad-hoc via aspirations-add-goal.sh (anytime)
24. Title conventions enforced: "Unblock:", "Investigate:", "Idea:"
25. Dedup instruction: check for similar existing goals before creating
26. Cross-aspiration placement: pick the RIGHT aspiration, not just current

### AQ7. Spark + Evolve Integration
27. Spark question pool has at least one idea-generating spark ("Is there a better way?")
28. /aspirations-evolve gap analysis checks for accumulated idea goals as aspiration signals (`idea-clusters.sh`)
29. /respond routes user ideas ("What if...?") to idea goals in relevant aspiration

### AQ8. /respond Discovery Pipeline
30. `/respond` Step 5 directive table includes "Observation / problem report" type
31. Observation directive creates **HIGH**-priority investigation goals (user-reported = urgent, not MEDIUM)
32. Observation directive says "No confirmation needed" (explicit override of Processing Rule #2)
33. Observation directive works in RUNNING and IDLE states; verbal-only in UNINITIALIZED
34. `/respond` has Step 7 "Discovery Check" — agent self-discoveries, RUNNING only, MEDIUM priority
35. Step 7 dedup runs AFTER Step 5 writes (sequential execution prevents duplicates)
36. **Runtime**: User reports problem during RUNNING → HIGH investigation goal created before loop resumes
37. **Runtime**: Agent notices anomaly during response → MEDIUM investigation goal created (Step 7)
38. `/respond` Step 5 directive table includes "Skill creation request" type (placed BEFORE "Idea/suggestion")
39. Skill creation directive creates goal with `skill: "/forge-skill"` — NOT `skill: null`
40. Skill creation directive delegates forge gates to execution time ("do NOT pre-check here")
41. Skill creation directive works in RUNNING and IDLE; verbal-only in UNINITIALIZED

### AQ9. Runtime
39. **Runtime**: Agent fixes error inline → optionally creates investigation goal ("why?") and/or idea goal ("prevent this?")
40. **Runtime**: Agent notices pattern during goal → creates idea or investigation goal → scored by goal-selector
41. **Runtime**: Unblocking goal completes → Phase 0.5b clears blocker → affected goals become selectable
42. **Runtime**: Accumulated ideas in one domain → /aspirations-evolve may create new aspiration

---

## AP. Convention Demand-Loading Architecture

Verifies that cognitive core conventions are demand-loaded via `core/config/conventions/` rather than always-loaded, and that skills correctly declare their dependencies.

### AP1. Convention Files Exist

1. Every `.md` file in `core/config/conventions/` has one row in `core/config/convention-index.md`, and every row names a file that exists
2. Required files: `aspirations.md`, `pipeline.md`, `experience.md`, `reasoning-guardrails.md`, `pattern-signatures.md`, `spark-questions.md`, `journal.md`, `tree-retrieval.md`, `goal-schemas.md`, `goal-selection.md`, `session-state.md`, `infrastructure.md`, `secrets.md`, `handoff-working-memory.md`, `working-memory.md`
3. `core/config/convention-index.md` holds the Convention Index table (moved out of CLAUDE.md 2026-12-18; CLAUDE.md keeps a pointer paragraph)

### AP2. Always-Loaded Files Are Slim

4. `.claude/rules/conventions.md` does NOT exist (deleted — content moved to `core/config/conventions/`)
5. `bash core/scripts/hot-path-size-gate.sh --check --no-ratchet` passes: `CLAUDE.md` plus the rules without `paths:` front matter stay under the ceiling in `core/config/hot-path-budget.yaml` (how it works: `core/config/conventions/hot-path-size-budget.md`)
6-9. Retired: the fixed character limits that stood here gave way to the budget in item 5

### AP3. Skill Front Matter Declarations

10. Every skill SKILL.md has a `conventions:` field in YAML front matter
11. Skills with non-empty `conventions:` lists have a "Step 0: Load Conventions" instruction referencing `load-conventions.sh`
12. Skills with `conventions: []` (reset) do NOT have Step 0
13. `/aspirations` conventions include: aspirations, pipeline, goal-schemas, session-state, handoff-working-memory, infrastructure, reasoning-guardrails, experience
14. `/boot` conventions include: aspirations, pipeline, session-state, handoff-working-memory, secrets, reasoning-guardrails, tree-retrieval, pattern-signatures, journal
15. `/verify-learning` conventions include all 13 convention files (loads everything for checklist)

### AP4. No Stale References

16. No file in the repository contains the string `.claude/rules/conventions.md` (grep returns 0 matches)
17. `core/config/verification-checklist.md` references point to `core/config/conventions/{topic}.md` or `CLAUDE.md`, not to deleted `conventions.md`

### AP5. Content Completeness

18. Each convention file contains the complete script API table for its topic (same row count as the original `conventions.md` section)
19. `core/config/conventions/infrastructure.md` contains the full error response protocol, infra health scripts, verify-before-assuming rules, AND knowledge reconciliation detailed protocol
20. `CLAUDE.md` Universal Conventions section contains: file formats, naming, dates, ID formats, priority values, key status values (Goals, Pipeline, Aspirations) with pointer to convention files for full per-entity lists, pipeline rules, self file format, skill invocation rules, code change verification, knowledge reconciliation imperative, tool usage + write permissions

### AP6. Runtime

21. **Runtime**: When a skill with `conventions: [aspirations, pipeline]` is invoked, it reads `core/config/conventions/aspirations.md` and `core/config/conventions/pipeline.md` before executing its first phase
22. **Runtime**: The agent can successfully run `/start` → boot → aspirations loop with convention files loaded on demand (no failures due to missing schema information)
23. **Runtime**: Skills use `load-conventions.sh` in Step 0 to check which conventions need reading — already-loaded conventions are skipped (context read dedup, section AT)

---

## AR. Compact Checkpoint Protocol (PreCompact/SessionStart Hooks)

Verifies that encoding state is preserved across autocompact cycles and processed in fresh context.

### AR1. Script Infrastructure
1. `core/scripts/precompact-checkpoint.py` exists — reads working memory, writes `agents/<agent>/session/compact-checkpoint.yaml`
2. `core/scripts/precompact-checkpoint.sh` exists — thin bash wrapper, delegates to .py
3. `core/scripts/postcompact-restore.py` exists — reads checkpoint, prints restoration message to stdout
4. `core/scripts/postcompact-restore.sh` exists — thin bash wrapper, delegates to .py
5. `precompact-checkpoint.py` reads `encoding_queue` from TOP-LEVEL of working-memory.yaml (not inside `slots`)
6. `precompact-checkpoint.py` accumulates across multiple compactions via `compact_count` and `prior_encoding_items`
7. `precompact-checkpoint.py` uses `os.replace()` for atomic write (Windows-safe)
8. `postcompact-restore.py` output is ASCII-safe (no Unicode box-drawing characters)
9. `postcompact-restore.py` prints STATE summary before BLOCKER details (not reversed)
9b. `precompact-checkpoint.py` extracts `retrieval_manifest` from `slots.active_context` as top-level checkpoint field
9c. `postcompact-restore.py` prints RETRIEVAL STATE section with goal_id, nodes, deliberation counts, and UTILIZATION FEEDBACK PENDING alarm when `utilization_pending: true`
9d. Both scripts have `sys.stderr.reconfigure(encoding="utf-8")` boilerplate (Windows cp1252 safety)
9e. `precompact-checkpoint.py` prints `[precompact] saved checkpoint #N: ...` to stderr after successful write
9f. `postcompact-restore.py` prints `[postcompact] restored checkpoint #N: ...` to stderr before stdout injection
9g. `postcompact-restore.py` `log()` uses `file=sys.stderr` — stdout is the agent context injection channel

### AR2. Hook Configuration
10. `.claude/settings.json` has `hooks.PreCompact` with `matcher: "auto"` pointing to `precompact-checkpoint.sh`
11. `.claude/settings.json` has `hooks.SessionStart` with `matcher: "compact"` pointing to `postcompact-restore.sh`
12. Both hooks have `timeout: 10` (seconds)
13. Hooks are in settings (session-level), NOT in skill front matter (which is skill-scoped)

### AR3. Aspirations Loop Integration (items 15-20b: core/config/orchestrator-branches/entry-file-dispatches.md)
14. `aspirations/SKILL.md` has Phase -0.5c between Phase -0.5 and Phase -1.5
15. Phase -0.5c checks for `agents/<agent>/session/compact-checkpoint.yaml` existence
16. Phase -0.5c restores encoding queue from checkpoint if working memory queue was lost
17. Phase -0.5c processes encoding queue with `budget = min(5, len(queue))` — smaller than full consolidation
18. Phase -0.5c uses `last_update_trigger: "compact_encoding"` on tree node updates
19. Phase -0.5c deletes checkpoint after consumption (one-shot)
20. Phase -0.5c restores knowledge_debt and micro_hypotheses if lost during compaction
20b. Phase -0.5c step 2.5 restores retrieval manifest if `utilization_pending == true` (bridges Phase 4.26 across compaction)

### AR4. Supporting Integration
21. `boot/SKILL.md` Phase -1.5 whitelist includes `compact-checkpoint.yaml`
22. `core/scripts/stop-hook.sh` tier 1-3 message mentions checkpoint existence when file is present
23. `core/config/conventions/session-state.md` documents `compact-checkpoint.yaml` (the CLAUDE.md signal files table moved out by g-353-151)
24. `CLAUDE.md` points to `core/config/conventions/session-state.md` for the compact checkpoint (its "Compact Checkpoint Protocol" section moved out by g-353-151)
25. `core/config/conventions/session-state.md` has "Compact Checkpoint" section

### AR5. Runtime
26. **Runtime**: After autocompact fires, `agents/<agent>/session/compact-checkpoint.yaml` exists with correct `compact_count`
27. **Runtime**: After compaction, context restoration message appears in agent's context (from SessionStart hook stdout)
28. **Runtime**: After loop re-entry, Phase -0.5c processes encoding items and deletes checkpoint
29. **Runtime**: After multiple compactions in one session, `compact_count` increments and `prior_encoding_items` accumulates
30. **Runtime**: g-001-07 (regular encoding flush) and Phase -0.5c (post-compaction encoding) complement each other without conflict
31. **Runtime**: After autocompact, terminal shows `[precompact]` and `[postcompact]` stderr lines (user-visible hook feedback)

### AR6. Blocked-Sleep Recovery (Phase -0.5e)
32. `precompact-checkpoint.py` saves `blocked_sleep_until` from `slots.get("blocked_sleep_until")` in checkpoint dict
33. `postcompact-restore.py` prints `BLOCKED-SLEEP ACTIVE` warning when checkpoint has non-null `blocked_sleep_until`
34. `aspirations/SKILL.md` has Phase -0.5e between Phase -0.5c and Phase -0.5d
35. Phase -0.5e reads `blocked_sleep_until` via `wm-read.sh`, resumes remaining sleep or expires if ≤15s, then clears slot
36. `aspirations/SKILL.md` Step B7 writes `blocked_sleep_until` to working memory BEFORE `sleep 300` and clears AFTER normal completion
37. Step B7 `wm-set.sh` precedes `sleep` — if compaction interrupts, the slot persists for Phase -0.5e recovery
38. **Runtime**: During all-blocked with compaction, at most ONE sleep process is active (no orphaned accumulation)
39. **Runtime**: After compaction during B7 sleep, Phase -0.5e resumes with decreasing remaining time across multiple compactions
40. **Runtime**: Stale `blocked_sleep_until` from a crashed session is expired (timestamp in past → remaining=0 → cleared)

### AR7. Full WM Snapshot (all_slots)
41. `precompact-checkpoint.py` saves `all_slots: slots` — the FULL `slots` dict from working memory, not a cherry-picked subset
42. `precompact-checkpoint.py` saves `slot_meta` dict — preserves slot age/activity tracking across compaction
43. `precompact-checkpoint.py` saves top-level WM keys: `goals_completed_this_session`, `aspiration_touched_last`
44. `postcompact-restore.py` reads `all_slots` from checkpoint and shows LOOP STATE (goals_completed, productive_goals, evolutions, etc.)
45. `postcompact-restore.py` shows GOALS COMPLETED THIS SESSION with count and last 10 IDs
46. `postcompact-restore.py` shows ADDITIONAL STATE for non-null scalar slots (active_strategy, session_goal, active_hypothesis, conclusions, sensory_buffer, episode_chain, domain_data, recent_violations)
47. `postcompact-restore.py` shows ALL unresolved blockers (no truncation to first 3)
48. `postcompact-restore.py` shows encoding queue up to 10 items (not 5)
49. `postcompact-restore.py` does NOT truncate active_context.summary (full text injected into fresh context)
50. Legacy checkpoint keys (active_context, micro_hypotheses, knowledge_debt, known_blockers) are retained alongside `all_slots` for backward compatibility

### AR8. Compact Slot Restoration Script
51. `core/scripts/compact-restore-slots.py` exists — reads `all_slots` from checkpoint, restores to WM with merge logic
52. `core/scripts/compact-restore-slots.sh` exists — thin bash wrapper, delegates to .py
53. Array merge: extends current WM arrays with checkpoint items not already present (dedup via JSON serialization)
54. Map merge: checkpoint values take precedence for non-null keys
55. Scalar overwrite: direct replacement when current is null/empty
56. Skip list: `archived_context` is skipped (stale by definition after compaction)
57. `slot_meta` timestamps restored from checkpoint (preserves age tracking accuracy)
58. Top-level WM keys restored: `goals_completed_this_session`, `aspiration_touched_last`, `last_goal_category`
59. Script outputs summary of restored/merged/skipped slots for LLM visibility
60. Script exits cleanly with "no checkpoint" when checkpoint file is missing (not an error)

### AR9. Execution Diary
61. `core/scripts/execution-diary.py` exists with subcommands: append, read, summary, trim
62. `core/scripts/execution-diary.sh` exists — thin bash wrapper, delegates to .py
63. Diary file path: `agents/<agent>/session/execution-diary.jsonl` (append-only JSONL)
64. `append` subcommand: requires `content` field, auto-adds `timestamp` if missing, validates `entry_type`
65. Valid entry types: decision, failure, finding, approach_change, observation, state_update
66. `read` subcommand: supports `--limit`, `--since`, `--goal`, `--json` filters
67. `trim` subcommand: removes entries older than N hours (default 8), uses atomic tmp+replace rewrite
68. `trim` keeps entries with no parseable timestamp (fail-open, never silently discard)
69. `postcompact-restore.py` reads last 10 diary entries and includes them in the EXECUTION DIARY section
70. `core/config/conventions/compact-recovery.md` documents diary integration and boot whitelist requirement

### AR10. Reasoning Snapshot
71. `core/scripts/reasoning-snapshot.py` exists with subcommands: write, read, clear
72. `core/scripts/reasoning-snapshot.sh` exists — thin bash wrapper, delegates to .py
73. Snapshot file path: `agents/<agent>/session/reasoning-snapshot.yaml`
74. `write` subcommand: accepts JSON or YAML from stdin, auto-adds `snapshot_at` timestamp
75. `write` subcommand: enriches with `context_used_pct` and `context_zone` from `context-budget.json` if available
76. `write` uses atomic write (tmp + `os.replace`)
77. `postcompact-restore.py` reads snapshot and includes REASONING SNAPSHOT section (current goal, approach, tried_and_failed, theory, next_step, key decisions, emerging patterns)
78. `core/config/conventions/compact-recovery.md` documents snapshot as tight-zone proactive checkpoint
79. `core/config/conventions/working-memory.md` references reasoning snapshot in Proactive Persistence section

---

## ARa. Pending Background Agent Tracking (Stop Hook Gate 2.5)

Verifies that background agents dispatched via `Agent(run_in_background=true)` are tracked
persistently and the stop hook allows graceful idle-waiting instead of forced loop re-entry.

### ARa1. Script Infrastructure
1. `core/scripts/pending-agents.py` exists — manages `agents/<agent>/session/pending-agents.yaml`
2. `core/scripts/pending-agents.sh` exists — thin bash wrapper, delegates to .py
3. `pending-agents.py` supports subcommands: register, deregister, deregister-team, list, has-pending, prune-stale, clear
4. `pending-agents.py` `has-pending` and `list` run `prune_stale` internally before returning — stale entries self-heal
5. `pending-agents.py` uses `os.replace()` for atomic write (Windows-safe)
6. `pending-agents.py` `deregister` and `deregister-team` delete file when list becomes empty (no orphaned empty files)
7. `pending-agents.py` has `sys.stderr.reconfigure(encoding="utf-8")` boilerplate (Windows cp1252 safety)

### ARa2. Stop Hook Integration
8. `stop-hook.sh` header comment lists Gate 2.5 in gate summary
9. `stop-hook.sh` header comment lists Gate 2.5 in counter lifecycle reset sources
10. `stop-hook.sh` Gate 2.5 is between Gate 2 (stop-loop) and counter increment — never reached if earlier gates pass
11. `stop-hook.sh` Gate 2.5 calls `has-pending` with `2>/dev/null` — script failure falls through (fail-open)
12. `stop-hook.sh` Gate 2.5 clears counter before exit 0 — prevents idle-wait episodes from accumulating toward safety valve
13. `stop-hook.sh` Gate 2.5 counter clear has a comment explaining why it must not be removed

### ARa3. Aspirations Loop Integration
14. `aspirations/SKILL.md` has Phase -0.5a between Phase -0.5 and Phase -0.5c
15. `core/config/orchestrator-branches/entry-file-dispatches.md` § Phase -0.5a checks for `agents/<agent>/session/pending-agents.yaml` existence (moved from `aspirations/SKILL.md`, which keeps a pointer naming the file; LLM-reduction item 463)
16. `core/config/orchestrator-branches/entry-file-dispatches.md` § Phase -0.5a calls `pending-agents.sh list --json` to enumerate pending agents
17. `core/config/orchestrator-branches/entry-file-dispatches.md` § Phase -0.5a deregisters agents whose results are available in context
18. Phase -0.5a calls `has-pending` at end to prune stale and clean up
19. `aspirations/SKILL.md` post-Phase 9.7 calls `pending-agents.sh deregister-team` after team shutdown
20. `aspirations-execute/SKILL.md` calls `pending-agents.sh register` BEFORE each `Agent()` dispatch (crash-safe ordering)

### ARa4. Supporting Integration
21. `boot/SKILL.md` Phase -1.5 whitelist includes `pending-agents.yaml`
22. `precompact-checkpoint.py` saves `pending_agents_count` to checkpoint (informational — file persists on disk)
23. `precompact-checkpoint.py` log summary includes agent count when > 0
24. `postcompact-restore.py` prints PENDING AGENTS warning when `pending_agents_count > 0`
25. `core/config/conventions/session-state.md` documents `pending-agents.yaml` (the CLAUDE.md signal files table moved out by g-353-151)
26. `core/config/conventions/session-state.md` has "Pending Background Agents" section

### ARa5. Runtime
27. **Runtime**: `pending-agents.sh register --id X --team Y --goal Z` creates `agents/<agent>/session/pending-agents.yaml`
28. **Runtime**: `pending-agents.sh has-pending` returns exit 0 when non-stale agents exist, exit 1 when empty/all-stale
29. **Runtime**: `pending-agents.sh deregister --id X` removes entry and deletes file when list empty
30. **Runtime**: `pending-agents.sh deregister-team --team Y` removes all team entries
31. **Runtime**: After staleness timeout (default 10 min), `has-pending` and `list` prune expired agents; `has-pending` returns exit 1 if none remain
32. **Runtime**: Stop hook allows stop (exit 0) when `pending-agents.yaml` has non-stale entries

---

## AS. Routine Outcome Fast-Path (outcome_class)

Recurring goals that find nothing to do (empty inbox, all healthy) skip expensive post-execution phases via `outcome_class`. Binary classification: `"deep"` (default — full pipeline with immediate tree encoding) and `"routine"` (recurring, no findings — reduced pipeline). Only recurring goals on success can be demoted from deep.

### AS1. Classification (aspirations-execute/SKILL.md)
1. Phase 4-post sets `outcome_class = "deep"` as default before any conditional
2. Only `goal.recurring AND goal_succeeded AND no findings` can produce `outcome_class = "routine"`
3. Recurring goals WITH findings remain `"deep"` (learning is the mission — no deferred encoding)
4. Non-recurring goals ALWAYS remain `"deep"` (structural constraint)
5. Failed goals ALWAYS remain `"deep"` (safety rule)
6. If uncertain, remains `"deep"` (fail-open — bias toward full treatment)
7. After Phase 4.1 guardrail check: `IF guardrail_found_issues: outcome_class = "deep"` (guardrails override routine)
8. `outcome_class` is listed in the Phase 4 return values comment

### AS2. Pipeline Gating (aspirations-execute/SKILL.md)
8. Phase 4.25 (experience archival) wrapped with `IF outcome_class != "routine":`
9. Phase 4.2 (domain steps) runs unconditionally (NOT gated by outcome_class)
10. Phase 4.26 (context utilization) feedback loop gated by `outcome_class != "routine"`, but `utilization_pending: false` clearing runs unconditionally for ALL outcomes

### AS3. Pipeline Gating (aspirations/SKILL.md)
11. Phase 6 (spark check) wrapped with `IF outcome_class == "deep":`
12. Phase 7 (aspiration-level check) runs unconditionally (NOT gated)
13. Phase 8 passes `outcome_class` to `/aspirations-state-update` (binary: routine/deep)
14. Phase 9 Part A (cadence/lifecycle triggers: `evolution_cadence`, `capability_unlock`) runs unconditionally — NOT gated by `outcome_class`
15. Phase 9 Part B (performance triggers: `accuracy_drop`, `consecutive_losses`, `pattern_divergence`, `stale_strategy`, `context_retrieval_ineffectiveness`) wrapped with `IF outcome_class == "deep":`
16. Phase 9 Part B resets `evolution_cadence.last_fired` when performance triggers fire evolution — prevents cadence from ignoring performance-triggered evolutions
17. Phase 9.5 (learning gate) has explicit routine bypass: `IF outcome_class == "routine": # No tree encoding needed`
18. Phase 9.7 (reflection counter) increments unconditionally — routine goals count toward 5-goal checkpoint

### AS4. State Update (aspirations-state-update/SKILL.md)
19. Skill description mentions `outcome_class` parameter (default: `"deep"`)
20. Body text describes binary paths: deep (all steps, immediate tree encoding), routine (Steps 1-4 + abbreviated Step 7)
21. Routine early-return block exists between Step 4 and Step 5 with `IF outcome_class == "routine":`
22. Routine path writes abbreviated journal: `"## {timestamp} — Routine: {goal.title}\nNo new items. Streak: {currentStreak}."`
23. Routine path still updates journal index via `journal-merge.sh` or `journal-add.sh`
24. Routine path has `RETURN` before Step 5 — Steps 5, 6, 8, 9 are explicitly skipped

### AS5. Anti-Drift Safeguard (aspirations/SKILL.md)
25. `routine_streaks[goal.id]` counter increments on each routine outcome
26. After 5 consecutive routine outcomes for same goal: `outcome_class` overridden to `"deep"`, counter reset to 0
27. Any deep outcome resets the per-goal counter to 0
28. Counter is ephemeral (in-memory) — autocompact reset fails open (more processing, not less)
28a. Global anti-drift fires after 8 consecutive routine outcomes across ALL goals (not per-goal)
28a1. Ratio-based anti-drift: fires when `routine_count_total / goals_completed >= 0.80` and `goals_completed >= 6` — catches interleaving pattern where different recurring goals alternate routine outcomes
28a2. `session_signals.routine_count_total` initialized to 0, incremented on every routine outcome (never resets mid-session), persisted across loop iterations via loop_state WM slot

### AS5a. Encoding Drift Safeguard (aspirations/SKILL.md + aspirations-state-update/SKILL.md)
28b. `session_signals.goals_since_last_tree_update` counter initialized to 0 at session start
28c. Counter increments by 1 every state-update via `iteration-close.sh` → `tree-encoding-drift-gate.sh` (bash single-writer; g-248-75)
28d. Counter resets to 0 by the gate when threshold crosses, OR by mid-session encoding-queue drain (Phase 11) when an item is encoded
28e. When counter >= `tree_encoding_drift_threshold` (config; default 3): bash gate sets `force_tree_encoding = "true"` in WM and resets counter (was LLM-residue Phase 8.0.6 — now bash; g-248-75)
28f. `aspirations-state-update` Step 8 reads `force_tree_encoding` from WM (via `encoding-decision.sh`) BEFORE the "new insight" gate
28g. When `force_tree_encoding` is true: `force_encoding = true`, flag cleared from WM, "new insight" gate bypassed
28h. Curator quality gate still runs on forced encodings — garbage is rejected even when force is active

### AS5b. Investigation Encoding Obligation (aspirations-state-update/SKILL.md)
28i. Investigation detection (`encoding-decision.sh`, field `investigation`): title starts with (Investigate, Research, Audit, Analyze, Diagnose, Trace, Review) OR category in (analysis, diagnosis, research)
28j. Title matching uses word-start (no colon required) — matches both "Audit web app..." and "Investigate: why..."
28k. Investigation goals with >500 chars output get `force_encoding = true` — bypasses "new insight" gate
28l. Investigation-aware curator weights: coverage 0.50, specificity 0.30, actionability 0.20 (vs default 0.40/0.35/0.25)
28m. Investigation-aware weights apply in the deep curator gate branch

### AS5c. Hardened Learning Gate Escape Hatch (aspirations-learning-gate/SKILL.md)
28n. Deep branch: "No tree encoding needed" requires structural justification (<100 chars output OR blocked/skipped status)
28o. Deep branch: if tree was NOT updated, learning gate checks sensory buffer for items scored >= 0.40 related to goal
28p. Deep branch: if high-value buffer items found, learning gate forces inline encoding (rejects "no insight" claim)
28q. Deep branch: if no buffer items but substantive output, creates HIGH-priority knowledge debt
28r. (Removed — standard branch no longer exists; deep branch handles all non-routine outcomes)

### AS5d. Mid-Session Encoding Queue Drain (aspirations/SKILL.md Phase 11)
28s. Phase 11 reads encoding_queue from WM after sensory buffer overflow handling
28t. Drain fires only when `len(encoding_queue) >= 3` (below that, consolidation is sufficient)
28u. Drains exactly 1 item per iteration (highest encoding_score) — bounded overhead
28v. Resets `goals_since_last_tree_update = 0` after successful drain (tree WAS updated)

### AS5e. Flag Consistency (aspirations-state-update/SKILL.md) — guard-046
28w. Deep branch: `step_8_wrote_insight = true` AND `step_8_tree_encoded = true` set at branch level (NOT inside capability check)
28x. (Removed — standard branch no longer exists; all non-routine outcomes use the deep branch)
28y. Else branch (no insight): both flags set to false
28z. Orchestrator drift tracking, Step 8.5, and Step 8.75 all gate on `step_8_wrote_insight` — never on `step_8_tree_encoded`

### AS6. Batched Execution (aspirations-execute/SKILL.md)
29. Batched execution section mentions `outcome_class` classification per batched goal
30. Phase 5 listed as "always runs", Phase 6 listed as "SKIP if routine"

### AS6a. Routine Spark (aspirations/SKILL.md + aspirations-spark/SKILL.md)
30a. `aspirations/SKILL.md` Phase 6 has ELIF branch: `outcome_class == "routine"` fires spark with `outcome_class="routine_spark"` every 3rd routine outcome (`routine_count_total % 3 == 0 AND > 0`)
30b. `aspirations-spark/SKILL.md` has "Routine Spark Mode" section: filters active questions to categories `hypothesis_generation`, `forward_prediction`, `experiential_hypothesis` only
30c. Routine spark handler ends with `RETURN` — skips full spark evaluation and Phase 6.5

### AS6b. Hypothesis Pipeline Health (aspirations-precheck/SKILL.md)
30d. Phase 0.5.2 uses `horizon` + `formed_date` for time-gate estimation — pipeline records do NOT have `resolves_no_earlier_than` (that field is on aspiration goals only)
30e. Default windows: session=immediate, short=formed_date+12h, long=formed_date+24h (from `hypothesis-conventions.md`)
30f. `hypothesis_pipeline_low_water_mark` is 4 (in `core/config/aspirations.yaml`)
30g. Phase 0.5.2 dedup checks both "Investigate: Prediction opportunities" AND "Generate hypotheses" title prefixes

### AS6c. Hypothesis Generation Goal (agent-aspirations-initial.jsonl)
30h. `agent-aspirations-initial.jsonl` asp-001 has g-001-10: recurring hypothesis generation goal (interval_hours: 6, precondition: 3 non-recurring goals completed)
30i. g-001-10 description steers toward user experience, system quality, emergent patterns over code behavior

### AS6d. Replay Precondition (agent-aspirations-initial.jsonl)
30j. g-001-05 precondition says "3 replay candidates" and instructs to run `pipeline-read.sh --replay-candidates` (counts resolved + archived)
30k. Threshold is 3 (not 5)

### AS6e. Spark Question Broadening (spark-questions.yaml)
30l. sq-009 text includes "user experience, system quality, emergent patterns, and domain outcomes"
30m. sq-c09 candidate exists with category `experiential_hypothesis`
30n. `core/config/spark-handlers/sq-009.md` (the sq-009 handler) has Step 0.1 category steering: steers away from saturated categories (3+ hypotheses in same category)

### AS7. Runtime
31. **Runtime**: After a recurring inbox check with no emails, journal shows `"Routine: Check inbox..."` (not full goal entry)
32. **Runtime**: After a recurring inbox check that FINDS an email, full experience trace is archived
33. **Runtime**: After 5 consecutive routine outcomes for a recurring goal, the 6th runs full pipeline (spark, tree, evolution)
33a. **Runtime**: After 4 consecutive goals without tree update, next state update reads `force_tree_encoding` from WM and bypasses "new insight" gate
33b. **Runtime**: An "Audit..." goal with >500 chars output produces `investigation: true` from `encoding-decision.sh` and forces encoding
33c. **Runtime**: When encoding queue reaches 3 items, Phase 11 drains 1 item to tree and resets drift counter
33d. **Runtime**: Every 3rd routine outcome fires a routine spark that evaluates only hypothesis-generating questions
33e. **Runtime**: When >80% of session goals are routine (after 6+ goals), ratio anti-drift forces deep pipeline
33f. **Runtime**: g-001-10 (or equivalent) fires every 6h and creates at least 1 hypothesis (or documents why none formable)

---

## AT. Context Read Deduplication (Convention Caching)

Verifies that the hook-based context deduplication system prevents redundant file reads between autocompact cycles, reducing context bloat and tool-call overhead.

### AT1. Script Infrastructure
1. `core/scripts/context-reads.py` exists with subcommands: gate, record, invalidate, check, check-file, clear, status
2. `core/scripts/context-reads-gate.sh` exists — PreToolUse[Read] hook wrapper, extracts file_path from stdin JSON
3. `core/scripts/context-reads-record.sh` exists — PostToolUse[Read] hook wrapper, extracts file_path from stdin JSON
4. `core/scripts/context-reads-invalidate.sh` exists — PostToolUse[Write,Edit] hook wrapper
5. `core/scripts/context-reads-clear.sh` exists — explicit clear wrapper
6. `core/scripts/load-conventions.sh` exists — batch convention check wrapper for skill Step 0
7. Gate and record wrappers detect partial reads (offset/limit/pages) and bypass tracking
8. `context-reads.py` scope filter tracks: `core/config/**`, `.claude/skills/**`, `world/knowledge/tree/**`, `world/conventions/**`
9. `context-reads.py` gate uses exit 2 (block with message) for tracked files, exit 0 (allow) for untracked
10. `context-reads.py` fail-open: any exception exits 0 (never bricks file access)
11. `context-reads.py` `SystemExit` re-raise preserves exit code 2 from gate (removing this line breaks all dedup)
12. `context-reads.py` path normalization uses forward slashes consistently (Windows compatibility)
13. `context-reads.py` `_read_raw_lines()` guards `TRACKER_PATH is None` (no-agent-bound state — not relying on exception handler)
14. `context-reads.py` `append_tracker()` guards `SESSION_DIR is None` (no-agent-bound state)
15. `context-reads.py` `remove_from_tracker()` guards `TRACKER_PATH is None` (no-agent-bound state)

### AT2. Hook Configuration
13. `.claude/settings.json` has `hooks.PreToolUse` with `matcher: "Read"` pointing to `context-reads-gate.sh`
13b. `.claude/settings.json` has `hooks.PreToolUse` with `matcher: "Skill"` pointing to `context-reads-skill-gate.sh`
14. `.claude/settings.json` has `hooks.PostToolUse` with `matcher: "Read"` pointing to `context-reads-record.sh`
15. `.claude/settings.json` has `hooks.PostToolUse` with `matcher: "Write"` pointing to `context-reads-invalidate.sh`
16. `.claude/settings.json` has `hooks.PostToolUse` with `matcher: "Edit"` pointing to `context-reads-invalidate.sh`
16b. No `PostToolUse` with `matcher: "Skill"` — PostToolUse does not fire for the Skill tool
17. All five hooks have `timeout: 5` (seconds)

### AT2b. Skill Invocation Deduplication
17b. `core/scripts/context-reads-skill-gate.sh` exists — PreToolUse[Skill] combined gate+record
17c. Gate script extracts `tool_input.skill` from stdin JSON, constructs `.claude/skills/<name>/SKILL.md` path
17d. Gate script sources `_platform.sh` BEFORE constructing skill_path (MSYS path conversion)
17e. Gate script uses `gate` subcommand with `&& rc=0 || rc=$?` idiom (captures exit code safely under `set -e`)
17f. Gate script outputs block message to stderr (Claude Code reads stderr for hook messages)
17g. **Runtime**: First `/prime` invocation allowed and recorded; second `/prime` blocked with "already in context"
17h. **Runtime**: After autocompact (tracker cleared), skill re-invokes normally

### AT3. Tracker Lifecycle
18. Tracker file is SESSION-ROUTED, not one fixed path — `tracker_path()` is the SSOT. Every session with a per-session dir (the reducer, a forked worker Body, every reader/assistant session) uses `agents/<agent>/sessions/<SID>/body-context-reads.txt`; the agent-wide `agents/<agent>/session/context-reads.txt` is left for a caller with no session id, or a session with no per-session dir. The discriminator is that dir (g-115-11179). Until then it was a forked `working-memory.yaml`, and concurrent unforked sessions erased each other's records through the one shared file. An omitted `--session-id` falls back to `$MIND_SID` (g-115-8976). Plain text either way, first line `#session:<id>`, remaining lines are paths (`#partial:` prefix = ranged read). This item read "Tracker file: agents/<agent>/session/context-reads.txt" until 2026-08-22 and that single-path wording is what made items 19–20 below look satisfied while the clear was hitting a file that did not exist on any worker box (g-115-7188).
19. **Behavioural** (replaces the presence-only "precompact-checkpoint.py deletes tracker file" that stood here until 2026-08-22): a compaction CLEARS the tracker the compacting session actually uses, and the clear is reachable from BOTH hook moments. Run `STORAGE_BACKEND=local py -3 -m pytest core/scripts/tests/test_context_reads_clear_wiring.py` — 11 tests. It pins the routing behaviourally (a `--session-id` clear removes a Body tracker, leaves the agent-wide one, and never reaches a PEER Body's) and pins both call sites statically (`sessionstart-orchestrator.sh` under source=compact, `precompact-checkpoint.sh` before its exec), including that `precompact-checkpoint.py` no longer hand-rolls its own `unlink()`. **Falsification check** (this is the part a presence-only item cannot do): delete the `context-reads-clear.sh` line from the `source=compact` block of `sessionstart-orchestrator.sh` and re-run — `test_sessionstart_clear_is_INSIDE_the_source_compact_gate` MUST go red. Verified 2026-08-22.
19a. **Runtime** (end-to-end, the symptom itself): with a tracker naming `.claude/skills/reflect/SKILL.md`, `printf '{"session_id":"<sid>","tool_input":{"skill":"reflect"}}' | bash core/scripts/context-reads-skill-gate.sh` exits **2** ("already in context"); after `printf '{"session_id":"<sid>","source":"compact"}' | bash core/scripts/sessionstart-orchestrator.sh`, the same invocation exits **0**. Measured 2026-08-22. Note the negative control belongs in the same run: `source=startup` must leave the tracker intact (guard-404 — compact != startup != resume), or the clear is wiping manifests whose content genuinely IS in context.
20. `context-reads.py clear` is idempotent (a second clear on an absent tracker exits 0 and prints `no tracker to clear`) and `--session-id` is LOAD-BEARING: a bare `clear` (no flag and no `$MIND_SID`) targets the agent-wide tracker and MUST leave a Body's tracker untouched. Both pinned in the file named in item 19; the bare-clear pin is the mutant that catches a future call site dropping the flag and silently restoring the g-115-7188 no-op.
21. `context-reads.py invalidate` only removes `world/knowledge/tree/**` paths (convention files are immutable)
22b. Gate and record wrappers extract `session_id` from hook stdin JSON and pass via `--session-id` flag
22c. `read_tracker()` detects stale sessions: if stored session ID differs from current, DELETES tracker and returns empty (self-healing). Since g-115-11179 this can fire only on the agent-wide file.
22d. **Behavioural** (g-115-11179): two live same-agent sessions keep separate read records. Run `STORAGE_BACKEND=local py -3 -m pytest core/scripts/tests/test_context_reads_session_routing.py` — 8 tests. They cover the two-session interleave, a dirless control proving that interleave reaches the mismatch delete, the `$MIND_SID` fallback for flagless callers, the pre-edit advisory staying silent while a peer session is active, and `Skill(aspirations)` re-entry under a session tracker (guard-802). On the pre-fix code 7 of the 8 fail and the control passes.
22d. `read_tracker()` runs BEFORE `is_in_scope()` in both gate and record — ordering is critical so out-of-scope reads (like working-memory.yaml) still clear stale trackers
22e. **Runtime**: Starting a new Claude Code session with stale tracker from previous session → first Read clears it automatically

### AT4. Batch Convention Loading (Step 0)
22. All 35 skills with non-empty `conventions:` have updated Step 0 instruction referencing `load-conventions.sh`
23. `load-conventions.sh` takes convention names as args, returns absolute paths of unloaded files
24. Empty output from `load-conventions.sh` means all conventions already loaded — agent skips reads

### AT5. Tree Summary Caching
25. `core/scripts/load-tree-summary.sh` exists — generates `_summary.json` from `_tree.yaml` if stale, outputs path if not tracked
26. `load-tree-summary.sh` never corrupts the cache on `tree-read.sh` failure: the generator runs to completion first, and `_tree_summary.py --out` writes a temp file and renames it in (temp file + mv pattern)
27. `load-tree-summary.sh` calls `invalidate` after a regeneration that changed the projection (clears stale tracker entry so agent re-Reads new content); an unchanged one (`_tree_summary.py` exit 3) calls `invalidate --keep-if-stamped`, which keeps the entry only while the file is the copy `check-file --stamp` handed this session (item 359)
28. `load-tree-summary.sh` uses `check-file` (not `check`) to test if `_summary.json` is tracked
29. `_summary.json` is under `world/knowledge/tree/` — in TRACKED_PREFIXES scope, hooks handle it automatically
30. `core/config/conventions/tree-retrieval.md` script table includes `load-tree-summary.sh` entry

### AT5b. Execute Protocol Digest Caching
31. `core/config/execute-protocol-digest.md` exists — compact (~136 line) digest of `aspirations-execute/SKILL.md`
32. Digest covers: Intelligent Retrieval (Steps 1-5c), Outcome Classification, Phase 4.0-4.5
33. `core/scripts/load-execute-protocol.sh` exists — sources `_platform.sh` BEFORE deriving paths (Windows/MSYS2 normalization)
34. `load-execute-protocol.sh` uses `check-file` (not `check`) — same pattern as `load-tree-summary.sh`
35. `core/config/execute-protocol-digest.md` is under `core/config/` — already in TRACKED_PREFIXES scope
36. `aspirations/SKILL.md` Phase 4 calls `load-execute-protocol.sh` (not direct `Read .claude/skills/aspirations-execute/SKILL.md`)
37. `aspirations/SKILL.md` Phase 9.5b (Retrieval Gate) references `load-execute-protocol.sh` for retroactive retrieval
38. **Runtime**: `load-execute-protocol.sh` first call outputs digest path; second call (after Read hook records) outputs nothing
39. **Runtime**: After autocompact, tracker clears and digest is re-read (~136 lines instead of ~636)

### AT5c. Consolidation Housekeeping Digest (graduated loading)

40a. `core/config/consolidation-housekeeping.md` exists — compact digest of Steps 2.6-10
40b. `core/scripts/consolidation-precheck.py` exists — checks all encoding queues in one shot
40c. `core/scripts/consolidation-precheck.sh` exists — sources `_platform.sh` BEFORE deriving paths
40d. `core/scripts/load-consolidation-housekeeping.sh` exists — uses `check-file` (same as execute digest)
40e. `consolidation-precheck.py` checks: micro_hypotheses, encoding_queue, knowledge_debt, conclusions, violations (recent_violations), unreflected, overflow_queue, lean_ceiling (from handoff.yaml)
40f. `consolidation-precheck.py` docstring says it is Step 0.1 (CONSOLIDATION TRIAGE GATE) and reads the lean ceiling from `consolidation-lean-streak`
40g. `aspirations-consolidate/SKILL.md` Step 0.1 runs `consolidation-precheck.sh` and takes `consolidation_tier` from its `tier` (one copy of the gate)
40h. `aspirations/SKILL.md` Session-End Consolidation calls `consolidation-precheck.sh` before routing
40i. `stop/SKILL.md` Step 4 calls `consolidation-precheck.sh` before routing
40j. `consolidation-housekeeping.md` handoff schema includes `consolidation_meta.consecutive_lean_sessions`
40k. `consolidation-housekeeping.md` Step 6 (tree rebalancing) runs always — NOT gated by stop_mode
40l. **Runtime**: `MIND_AGENT=<agent> consolidation-precheck.sh` returns valid JSON with `verdict` field
40m. **Runtime**: When all WM queues empty and no lean ceiling, verdict is `"FAST"`

### AT6. Known Limitation
40. Subagent Read calls share the tracker file — subagent reads may cause the main agent's gate to block files not in the main agent's context. Self-corrects at compaction.

### AT7. Runtime
41. **Runtime**: After reading a convention file, `context-reads.py status` shows it tracked
42. **Runtime**: Second Read of same convention file is blocked with "Already in context" message
43. **Runtime**: Partial read (with offset or limit) is NOT blocked and NOT recorded
44. **Runtime**: After editing a tree node, that node is removed from tracker (re-read allowed)
45. **Runtime**: `load-conventions.sh aspirations pipeline` returns only unloaded convention paths
46. **Runtime**: After autocompact, tracker is cleared and all files can be re-read
47. **Runtime**: `agents/<agent>/session/working-memory.yaml` reads are never tracked (out of scope)
48. **Runtime**: `load-tree-summary.sh` first call outputs path; second call outputs nothing (cached)
49. **Runtime**: After `tree-update.sh --set` modifies `_tree.yaml`, `load-tree-summary.sh` regenerates and outputs path when the write changed a projected field (`_tree_summary.py` PROJECTED_FIELDS); after a counter-only `--increment`, or a `--set` of a field it does not project, it outputs nothing and leaves `_summary.json` byte-identical

---

## AF. Actionable Findings Gate (Step 8.5)

### AF1. Gate Structure
1. `aspirations-state-update/SKILL.md` Step 8.5 exists between Step 8 (tree encoding) and the closing block
2. Step 8.5 runs for deep outcomes (after routine early-return block)
3. Step 8.5 has instant-skip when Step 8 did NOT write new insight (no `step_8_wrote_insight`)
4. Investigation goals (title starts with Investigate, Research, Audit, etc.) get mandatory binary fallback check even without keyword match

### AF2. Signal Detection
5. Gate checks for 4 keyword patterns: `root_cause`, `bug_identified`, `proposed_fix`, `unimplemented_action`
6. Each pattern uses keyword matching on the compressed insight text from Step 8
6a. Each pattern includes negative filters (resolution keywords within 50-char window) to suppress already-resolved findings
7. Investigation goals with zero keyword hits fall through to binary LLM check ("informational or needs action?")

### AF3. Goal Creation
8. `root_cause`, `bug_identified`, `investigation_finding` signals create Unblock goals (HIGH priority)
9. `proposed_fix`, `unimplemented_action` signals create Idea goals (MEDIUM priority)
10. All created goals include `discovered_by` (source goal ID) and `discovery_type` (signal type) fields
11. Goals created via `aspirations-add-goal.sh` (not direct JSONL edit)
12. Dedup check runs against active goal titles (pending/in-progress) PLUS completed sibling goal titles (same aspiration only)

### AF4. Runtime
13. **Runtime**: After completing an Investigation goal with root cause findings, a new Unblock goal appears
14. **Runtime**: Journal entry mentions "Findings gate" when signals detected
15. **Runtime**: Routine outcomes never trigger the gate (early return at Step 4)
16. **Runtime**: Investigation finding root cause already fixed by sibling goal does NOT create duplicate Unblock goal

---

## ACR. Aspiration Completion Review (Phase 7.5)

### ACR1. Gate Structure
1. Phase 7.5 exists in `aspirations-complete-review/SKILL.md` between `run_aspiration_spark()` and archival
2. `goals_added_to_completing_asp` initialized to 0 at Phase 7.5 entry, incremented during routing
3. Single archival point at bottom of Phase 7, guarded by `goals_added_to_completing_asp == 0`
4. Skipped/expired goals produce `abandoned_goal` findings (HIGH priority)
5. Step 7.5.2b (Motivation Fulfillment Check) exists between findings scan and Step 7.5.3 early exit
6. Step 7.5.2b can increment `goals_added_to_completing_asp` independently of structural findings

### ACR2. Experience Scanning
5. Each non-recurring goal checked via `experience-read.sh --goal <goal-id>`
6. Summary scanned first (cheap); content_path read only when summary triggers signal
7. Goals without experience entries: verification.outcomes checked for partial signals
8. Keyword patterns include negative filters (e.g., "root cause" + NOT "fixed/resolved")

### ACR3. Dedup and Routing
9. Dedup runs against ALL active aspirations' goal titles (pending/in-progress AND completed statuses)
10. Three-tier routing: A) same aspiration, B) other active aspiration, C) new aspiration
11. Route C invokes `/create-aspiration from-self` with follow-up context

### ACR4. Archival Gate
12. If goals added to completing aspiration: archival deferred, aspiration continues
13. If findings routed elsewhere only: archival proceeds normally
14. Step 7.5.3 early exit checks BOTH `outstanding_findings == 0` AND `goals_added_to_completing_asp == 0`
15. Clean aspirations (zero findings AND motivation fulfilled): single-line output, archival proceeds

### ACR4b. Motivation Fulfillment Check
16. Step 7.5.2b reads `asp.motivation` and evaluates whether completed goals actually fulfilled it
17. Unfulfilled motivation with < 10 completed goals: 1-3 follow-up goals generated
18. Fulfilled motivation OR >= 10 completed goals: passes through to archival
19. Motivation check fires BEFORE Step 7.5.3 early exit — can reopen even structurally clean aspirations

### ACR5. Notification
20. User notified when follow-up goals created (via forged notification skill or pending-questions fallback)
21. Journal entry records findings count, dedup count, routing destinations

### ACR6. Runtime
22. **Runtime**: Aspiration with unresolved root cause in experience → follow-up Unblock goal created before archival
23. **Runtime**: Aspiration with all clean experiences AND fulfilled motivation → "clean completion" output, archived normally
24. **Runtime**: Aspiration with skipped goals → abandoned_goal findings created as HIGH priority
25. **Runtime**: Finding already addressed by a completed goal in another aspiration does NOT create duplicate follow-up goal
26. **Runtime**: Aspiration with clean experiences but unfulfilled motivation → follow-up goals added, archival deferred
27. **Runtime**: Aspiration with 10+ completed goals → motivation check passes through regardless (growth guard)

---

## AV. Mandatory Goal Selection (Post-Compaction Fabrication Guard)

Verifies the agent always runs `goal-selector.sh` before claiming goals are blocked.

### AV1. Convention & Wiring

1. `core/config/conventions/goal-selection.md` exists with Single Authority Rule
2. `aspirations/SKILL.md` conventions list includes `goal-selection`
3. `aspirations/SKILL.md` Phase 2 ELSE block has assertion comment referencing `core/config/conventions/goal-selection.md`
4. `core/scripts/postcompact-restore.py` output includes "MANDATORY: Phase 2 requires `goal-selector.sh`"
5. `core/config/convention-index.md` has a `goal-selection.md` row (the table moved out of CLAUDE.md 2026-12-18)

### AV2. Knowledge & Memory

6. `world/knowledge/tree/system.md` has "Loop Integrity" section with goal-selection lesson
7. `world/knowledge/tree/_tree.yaml` system node summary mentions "loop integrity"

### AV3. Runtime

8. **Runtime**: Agent never claims "all goals are blocked" without `goal-selector.sh` output in the same iteration
9. **Runtime**: After autocompact, first loop re-entry runs `goal-selector.sh` in Phase 2 (not narrative assessment)
10. **Runtime**: If `goal-selector.sh` returns candidates, agent executes top-scoring one (no ad-hoc override)

---

## AX. Split-by-Nature Tree Metadata (No Duplication)

Verifies scoring/structural metadata lives exclusively in `_tree.yaml`, with `.md` front matter containing only content-provenance fields. Eliminates the dual-source drift bug where interrupted writes left `.md` and `_tree.yaml` inconsistent.

### AX1. Schema Split

1. `.md` front matter contains ONLY: `topic`, `entities`, `temporal_validity`, `sources`, `last_update_trigger` (plus L1 legacy: `domain`, `level`, `topics`)
2. `.md` front matter does NOT contain: `confidence`, `capability_level`, `accuracy`, `sample_size`, `article_count`, `node_type`, `domain_confidence`, `depth`, `parent`, `last_updated`, `children`
3. `_tree.yaml` nodes contain all scoring fields: `confidence`, `capability_level`, `accuracy`, `sample_size`
4. `_tree.yaml` nodes contain all structural fields: `depth`, `parent`, `node_type`, `children`, `child_count`, `article_count`
5. `core/config/knowledge-conventions.md` documents the minimal `.md` front matter schema with explicit "ONLY in `_tree.yaml`" list
6. `core/config/tree.yaml` `node_file_front_matter` template has only: `topic`, `entities`, `temporal_validity`, `sources`, `last_update_trigger`
7. `core/config/tree.yaml` `l1_file_front_matter` template has only: `domain`, `level`, `topics`, `last_update_trigger`
8. `core/config/knowledge-conventions.md` Interior vs Leaf Invariant says `node_type` lives in `_tree.yaml` (not `.md` front matter)

### AX2. Retrieval Independence

9. `tree_match.py` `build_concept_index()` (used by `retrieve.py`) reads ONLY `entities` from `.md` front matter (no scoring field reads)
10. `retrieve.py` has no backfill code reading `.md` front matter into node dicts
11. `retrieve.py` has protective comment above entity reading: "confidence/capability_level are NOT read from .md"
12. `tree_match.py` `_compute_match_score()` (used by `retrieve.py`) reads `confidence` and `capability_level` from node dict (= `_tree.yaml`) only

### AX3. Phase 2 Follow-Up (Skills Stop Dual-Writing)

13. Skills `/tree`, `/reflect-tree-update`, `/review-hypotheses`, `/aspirations-state-update`, `/aspirations-consolidate`, `/research-topic` updated to stop writing migrated fields to `.md` front matter (Phase 2 complete)

### AX4. Runtime

21. **Runtime**: `tree-read.sh --validate` returns `{"valid": true}` after migration
22. **Runtime**: `retrieve.sh --category <any> --depth medium` returns nodes whose `confidence` is the index value (`null` when the index holds none, never `0`), each with its `capability_level` and `level_basis`
23. **Runtime**: Spot-check 3 `.md` files — front matter has only KEEP fields (topic, entities, temporal_validity, sources, last_update_trigger)
24. **Runtime**: After `/tree maintain` SPROUT creates a new node, `_tree.yaml` has `capability_level` and `confidence` for it

---

## AY. Unified Work Planning Pipeline

Verifies the Self-anchored alignment check replaces binary boredom, `--plan` flag enables web research + deliberation, and aspiration-level spark de-duplication prevents double generation.

### AY1. Alignment Script

1. `core/scripts/work-alignment.py` exists with `check` subcommand
2. `core/scripts/work-alignment.sh` exists as bash wrapper (same pattern as `goal-selector.sh`)
3. `bash core/scripts/work-alignment.sh check` outputs JSON with 7 fields: `self_priorities`, `covered_priorities`, `uncovered_priorities`, `hours_since_novel_goal`, `recurring_ratio`, `active_aspiration_count`, `goal_category_distribution`, plus `config_thresholds`
4. `self_priorities` are extracted from `agents/<agent>/self.md` numbered items and `##` headers
5. `covered_priorities` uses term matching (50% of 3+ char terms) against active aspiration titles, descriptions, and goal titles
6. `hours_since_novel_goal` uses `firstAchievedAt` for recurring goals with any achievedCount (not just achievedCount==1)
7. `recurring_ratio` is null when neither `--recurring R/M` nor `--ranked-goals` is provided, otherwise a 0.0–1.0 float
8. Script outputs raw metrics only — no boolean decisions, no "should plan" field

### AY2. Config

9. `core/config/aspirations.yaml` has `planning:` section with: `check_interval_goals` (default 3), `novelty_drought_hours` (default 48), `maintenance_threshold` (default 0.70)
10. `core/config/aspirations.yaml` `modifiable:` has bounds for all three planning thresholds
11. Thresholds are described as guidelines for LLM interpretation, not hard gates

### AY3. Create-Aspiration Skill

12. `create-aspiration/SKILL.md` documents `--plan` flag in invocation patterns table
13. Step 2.5 (Self-Grounded Web Research) is `--plan` only — reads Self and tree for research queries
14. Step 3.5 (Structured Deliberation) is `--plan` only — re-reads Self, evaluates candidates, journals the planning cycle
15. Context-Aware Routing section documents auto-detection for `follow_up_context`, `discovery_context`, `forge_context`, `batch_context`
16. Chaining section does NOT list `work-alignment.sh` (alignment data is passed in, not called by this skill)
17. Self is read at 3 points during `--plan`: Step 1 (baseline), Step 2.5 (research), Step 3.5 (deliberation)

### AY4. Aspirations Loop Integration

18. Phase -0.5 initializes `goals_since_last_alignment_check = 0`
19. Phase 0.5 (health check, `active_count < 2`) uses `--plan`
20. Phase 2 alignment check is guarded by `IF ranked_goals is non-empty` (prevents double invocation with no-goals path)
21. Phase 2 alignment check increments counter and runs `work-alignment.sh` when counter >= `check_interval_goals` OR all goals are recurring
22. Phase 2 no-goals fallback uses `--plan`
23. Phase 7 archival (aspiration completed) uses `--plan`
24. Old binary boredom check (lines 306-313 "Creative boredom: only maintenance goals available?") is GONE — replaced by alignment check

### AY5. De-Duplication

25. The aspiration-level spark (`core/config/spark-aspiration-level.md`, read from `aspirations-spark/SKILL.md`) does NOT invoke `/create-aspiration`
26. Aspiration-level spark (`core/config/spark-aspiration-level.md`) STILL has the 3 reflective questions
27. Replacement text in `core/config/spark-aspiration-level.md` says "handled by Phase 7 archival" — points to the single generation site
28. Aspiration completion triggers ONE `/create-aspiration` call (Phase 7), not two

### AY6. Evolve Integration

29. `aspirations-evolve/SKILL.md` step 3 (gap analysis) uses `--plan`

### AY7. Runtime

30. **Runtime**: `bash core/scripts/work-alignment.sh check` returns valid JSON with non-empty `self_priorities`
31. **Runtime**: During a session, the alignment check fires after `check_interval_goals` iterations (check journal for "planning_cycle" events)
32. **Runtime**: After an aspiration completes, only ONE `/create-aspiration` invocation appears in output (not two)

---

## IL. Interaction Learning (/respond Step 7.5)

1. User shares domain insight (e.g. "the way X works is Y because Z") → reasoning bank entry created with `tags: ["user-provided"]`
2. User gives behavioral feedback (e.g. "don't do that, instead do X") → guardrail created with `source: "user-interaction"`
3. User makes testable prediction (e.g. "I think X causes Y") → pipeline hypothesis created at stage `discovered`
4. Simple Q&A (e.g. "what's the status?") → no artifacts created, notability assessment returns immediately
5. Duplicate insight → existing rb entry strengthened (`times_helpful` incremented), no new entry
6. Duplicate feedback → existing guardrail strengthened (`utilization.times_active` incremented), no new entry
7. Experience record created for notable interactions with type `user_interaction`
8. Journal entry appended for interactions where learning occurred
9. Works in IDLE state (no RUNNING requirement)
10. Skipped in UNINITIALIZED state (no <agent>/ directory)
11. Step 6 fact corrections are NOT re-processed by Step 7.5 (ownership boundary respected)
12. `core/scripts/experience.py` VALID_TYPES includes `user_interaction` and `execution_reflection`

---

## PF. Platform Fix (MSYS Path Conversion)

Verifies the cross-platform bash wrapper pattern that prevents Git Bash on Windows from mangling `/skill-name` arguments.

### PF1. Infrastructure

1. `core/scripts/_platform.sh` exists with `cygpath -m` + `MSYS_NO_PATHCONV=1` inside an `MSYSTEM` guard
2. All bash wrappers that `exec python3` have `source "$REPO_ROOT/core/scripts/_platform.sh"` AFTER `REPO_ROOT` is set and BEFORE the `exec` line
3. No bash wrapper has a bare `export MSYS_NO_PATHCONV=1` line (must go through `_platform.sh`)
4. Scripts using `$SCRIPT_DIR` instead of `$REPO_ROOT` must compute `REPO_ROOT` before sourcing `_platform.sh`

### PF2. _paths.sh Safety Under set -u

5. `_paths.sh` uses `${MIND_AGENT:-}` — safe under `set -u` when MIND_AGENT is unset
6. All hook scripts source `_paths.sh` with `set -euo pipefail` — if `_paths.sh` crashes, ALL hooks die silently (stop hook, read dedup, compaction checkpoint)
7. `_paths.sh` sets `AGENT_DIR=""` (not unset) when no agent bound — all downstream `[ -n "$AGENT_DIR" ]` checks work

### PF3. Runtime

8. **Runtime**: `bash core/scripts/aspirations-update-goal.sh <id> skill /some-skill` stores `/some-skill` (not `C:/Program Files/Git/some-skill`)
9. **Runtime**: Hook scripts (`context-reads-gate.sh`, `context-reads-invalidate.sh`) run without path errors
10. **Runtime**: `MIND_AGENT="" bash core/scripts/stop-hook.sh < /dev/null` exits 0 (not crash) — stop hook survives no-agent state

---

## FS. Forged Skills Integrity

### FS1. Gitignore
1. Every entry in `world/forged-skills.yaml` has a matching `.claude/skills/{name}/` line in `.gitignore`
2. Base skills (e.g., `/tree`) are NOT in `.gitignore` — they are git-tracked
3. `forge-skill/SKILL.md` Step 4 includes adding to `.gitignore`
4. `forge-skill/SKILL.md` `/forge-skill check` audit verifies gitignore entries
5. `forged-skills.yaml` entries with `gap_ref` cross-reference to matching `skill-gaps.yaml` entries with `forged_into`

### FS2. World-Level Single Source of Truth
6. `world/forged-skills.yaml` is the ONLY forged skills registry — no `agents/<agent>/forged-skills.yaml` exists (except tombstone)
7. Every entry in `world/forged-skills.yaml` has a `forged_by` field (provenance tracking)
8. `world/skill-relations.yaml` is the ONLY skill relations store — no `agents/<agent>/skill-relations.yaml` exists
9. Companion scripts live in `world/scripts/` — no `agents/<agent>/scripts/` directories exist
10. `init-world.sh` creates `forged-skills.yaml`, `skill-relations.yaml`, and `scripts/` directory
11. `init-agent.sh` does NOT create `forged-skills.yaml` or `skill-relations.yaml`
12. `skill-relations.py` imports `WORLD_DIR` (not `AGENT_DIR`) for relations path
13. `.claude/rules/forged-skill-resolution.md` points to `world/forged-skills.yaml`

---

## SC. Stop Consolidation (stop_mode)

### SC1. Skill Definitions

1. `stop/SKILL.md` RUNNING section runs `consolidation-precheck.sh` then routes to full skill or housekeeping digest
2. `stop/SKILL.md` resets in-progress goals to pending via `aspirations-query.sh --goal-status in-progress` BEFORE invoking consolidation (does NOT load full compact file)
3. `stop/SKILL.md` Chaining section lists `/aspirations-consolidate` as a callee
4. `aspirations-consolidate/SKILL.md` has `## Parameters` section documenting `stop_mode`
5. Steps 7, 7.5, 8, 8.7, 10 each have `(skip in stop_mode)` annotation and `IF stop_mode != true:` gate. Step 6 runs always.
6. Step 8.7 "Store user goal count" is INSIDE the `IF stop_mode != true:` block (not dangling outside)
7. Step 10 has early RETURN when `stop_mode == true` (before the `/boot` invocation)
8. `aspirations/SKILL.md` Session-End Consolidation notes mention /stop as a caller with stop_mode
9. `aspirations/SKILL.md` chaining table lists `/stop (stop_mode)` for aspirations-consolidate

### SC2. Runtime (after a /start → /stop cycle)

10. `agents/<agent>/session/handoff.yaml` exists after /stop (Step 9 ran)
11. `agents/<agent>/session/working-memory.yaml` is reset to template state (Steps 4-5 ran)
12. Journal entry has "## Consolidation" section (Step 3 ran)
13. No "Interrupted Session — Sensory Buffer Snapshot" in journal (old mini-consolidation gone)
15. Next `/start` detects handoff.yaml and enters continuation mode

---

## AZ. Aspiration Grooming (reflect-maintain)

### AG1. Infrastructure
1. `.claude/skills/reflect-maintain/SKILL.md` (Aspirations mode) exists with `user-invocable: false`, `parent-skill: reflect`
2. `.claude/skills/reflect/SKILL.md` has `--curate-aspirations` mode entry
3. `core/config/reflect-modes/full-cycle.md` (`/reflect --full-cycle`) includes step 1.75 curate-aspirations

### AG2. Candidate Detection
4. Grooming detects goals with `started` set but `achievedCount == 0` (stuck)
5. Grooming detects goals with all `blocked_by` dependencies resolved (stale blockers)
6. Grooming detects goals with expired `deferred_until` (operational stale)
7. Grooming skips recurring goals (they reset naturally)

### AG3. Evidence Cross-Reference
8. Grooming reads `experience-read.sh --category` for each candidate
9. Grooming reads `retrieve.sh --category --depth shallow` for each candidate
10. Grooming checks sibling goals in same aspiration for overlap

### AG4. Decisions
11. Grooming decisions are never automatic — agent must cite specific evidence
12. COMPLETE/SKIP decisions trigger knowledge reconciliation (M.11-12 pattern)
13. Aspiration auto-completion fires when all goals are complete/skipped after grooming

### AG5. Runtime
14. **Runtime**: After `--full-cycle` with stuck goals, grooming_result shows candidates processed
15. **Runtime**: Groomed goals have evolution-log entries with event "aspiration_grooming"

---

## BA. Auto-Memory Disabled (Knowledge Tree is Single Source of Truth)

Verifies that Claude Code's built-in auto-memory is disabled. All persistent knowledge uses the agent's own systems: knowledge tree, guardrails, reasoning bank.

### BA1. Settings

1. `.claude/settings.local.json` has `"autoMemoryEnabled": false` — platform-level kill switch
2. `.claude/settings.local.json` deny array has `"Edit(*/.claude/projects/*/memory/*)"` — permission-level block (an Edit rule covers every file-editing tool; a `Write(...)` twin is dead weight, guard-6856)

### BA2. Rule File (retired)

3-5. Retired 2026-12-19 with `.claude/rules/no-auto-memory.md`: BA1's setting and deny rule enforce this mechanically, and `core/config/conventions/learning-routing.md` holds the routing the rule listed.

### BA3. Respond Skill

6. `/respond` Step 5 "Remember fact/preference" directive routes to knowledge tree via `/tree add`
7. `/respond` Step 5 "Remember fact/preference" directive explicitly says "NEVER use platform auto-memory"

### BA4. Runtime

8. **Runtime**: When user says "remember X", agent uses `/tree add` or working memory — no Write to `~/.claude/projects/*/memory/`
9. **Runtime**: Auto-memory `MEMORY.md` is NOT injected into conversation context (verify: no `Contents of ...memory\MEMORY.md` system-reminder block)
10. **Runtime**: Agent learning from goal execution writes to guardrails/reasoning bank, not auto-memory files

---

## BC. Settings Split (Framework vs User)

Verifies that framework-critical settings (hooks, deny rules) live in the committed `settings.json`, not in the gitignored `settings.local.json`. Cloners must receive framework protections without copying user-specific config.

### BC1. File Placement

1. `.claude/settings.json` exists and is committed (framework hooks + deny rules)
2. `.claude/settings.local.json` is listed in `.gitignore`
3. `.claude/settings.local.json` is NOT tracked by git (`git ls-files --error-unmatch .claude/settings.local.json` returns error)

### BC2. Framework Deny Rules

4. `settings.json` `permissions.deny` includes deny entries for ALL base skill directories (35 total)
5. `settings.json` `permissions.deny` does NOT contain `*/core/scripts/*` pattern — collides with writable `world/scripts/`
6. `settings.json` `permissions.deny` includes `Edit(*/core/config/*)`, `Edit(*/.claude/rules/*)`, `Edit(*/CLAUDE.md)`
7. `settings.json` `permissions.deny` includes `Edit(*/world/knowledge/tree/_tree.yaml)` and `Edit(*/world/*.jsonl)` and `Edit(*/<agent>/*.jsonl)` — forces script access

### BC3. Framework Hooks

8. `settings.json` has all 6 hooks: PreToolUse[Read], PostToolUse[Read], PostToolUse[Write], PostToolUse[Edit], PreCompact[auto], SessionStart[compact]
9. `settings.local.json` has NO hooks section — all hooks live in `settings.json`
10. Hook commands use relative paths (`bash core/scripts/...`) — work from any clone location

### BC4. User-Only in Local

11. `settings.local.json` contains ONLY: user `allow` permissions, user `deny` (auto-memory), `outputStyle`, `env` vars, `autoMemoryEnabled`
12. No framework deny rules (skill protection, config protection) appear in `settings.local.json`

---

## BE. Aspirations Compact Cache (Context Dedup)

Verifies the aspirations compact cache reduces repeated context loading from `aspirations-read.sh --active` (60KB+ per call, 3-5 calls per iteration).

### BE1. Script Infrastructure

1. `mind_api/src/endpoints/aspirations.py` has `_COMPACT_GOAL_KEEP` set (compact-projection SSOT since g-115-2499 — the CLI `COMPACT_GOAL_KEEP` copy and `compact_aspiration()` helper are retired; `core/scripts/aspirations.py` keeps only a breadcrumb comment)
2. `aspirations-read.sh --active-compact` routes to the daemon (no CLI read path — daemon-only cutover)
3. `aspirations-read.sh --active-compact` output has `id`, `title`, `status` but NOT `description`, NOT `verification`
4. `core/scripts/load-aspirations-compact.sh` exists, follows `load-tree-summary.sh` pattern (staleness check, atomic write, invalidate, check-file)
5. `core/scripts/load-aspirations-compact.sh` sources `_platform.sh` (MSYS path fix)
6. `core/scripts/context-reads.py` has `TRACKED_FILES` list containing `aspirations-compact.json` path
7. `core/scripts/context-reads.py` `is_in_scope()` checks `TRACKED_FILES` before `TRACKED_PREFIXES`
8. `core/scripts/context-reads.py` `cmd_invalidate()` allows invalidation of tracked files (early return before tree-prefix check)

### BE2. Convention & Documentation

9. `core/config/conventions/aspirations.md` script table includes `load-aspirations-compact.sh` and `--active-compact`
10. `core/config/session-manifest.yaml` lists `aspirations-compact.json` (CLAUDE.md's signal list moved out by g-353-151)

### BE3. Skill File Migration

11. 16+ skill files use `load-aspirations-compact.sh` instead of `aspirations-read.sh --active`
12. `aspirations-select/SKILL.md` Phase 2.9 calls `worker_execute.py entry-brief <goal-id>` after goal selection (`aspirations-read.sh --id <asp-id>` for a cross-agent pick) — provides full detail (description, verification) for Phase 3-5
13. Phase 2.9 comment says "do NOT remove this or execution runs blind"
14. `boot/SKILL.md` dashboard display (Step 2) KEEPS `aspirations-read.sh --active` (full detail needed)
15. `backlog-report/SKILL.md` KEEPS `aspirations-read.sh --active` (full detail user report)
16. `decompose/SKILL.md` KEEPS `aspirations-read.sh --active` (needs description + verification)

### BE4. Runtime

17. **Runtime**: `aspirations-read.sh --active-compact | wc -c` is significantly smaller than `aspirations-read.sh --active | wc -c`
18. **Runtime**: `load-aspirations-compact.sh` first call returns path; after Read, second call returns empty (dedup working)
19. **Runtime**: After `aspirations-update-goal.sh`, next `load-aspirations-compact.sh` regenerates cache (staleness detected)
20. **Runtime**: After autocompact, compact cache file is re-read (tracker cleared by PreCompact hook)
21. **Runtime**: Phase 2.9 `entry-brief` call provides goal with `description` and `verification` fields for execution
21a. **Runtime**: `aspirations-compact.json` stays under Read-tool 256KB cap. bravo g-115-194 found pretty-print `indent=2` inflated the file from 234KB → 335KB via whitespace alone — 30% of the file was structural spaces. Fix g-115-196 (2026-04-24), now in `mind_api/src/endpoints/aspirations.py`: `indent=None, separators=(",", ":")`. Guard against regression to indent=2 or looser separators.
   Bash: for agent in alpha bravo; do f="$HOME/../.../$agent/session/aspirations-compact.json"; [ -f "$f" ] && python3 -c "import os,sys; s=os.path.getsize(sys.argv[1]); assert s < 262144, f'{sys.argv[1]}: {s} bytes > 256KB cap'; print(f'OK: {sys.argv[1]} {s} bytes')" "$f" || echo "$f: missing (cache may not yet be populated — re-run load-aspirations-compact.sh)"; done
   Bash: grep -n 'json.dumps(compact' mind_api/src/endpoints/aspirations.py — verify indent=None separators=(",", ":") present; indent=2 is a regression

### BE5. Targeted Goal Query (aspirations-query.sh)

22. `mind_api/src/endpoints/aspirations_query.py` has the `query` handler behind the wrapper's `--goal-status`, `--goal-field`, `--title-contains` flags
23. `core/scripts/aspirations-query.sh` exists as thin shell wrapper (same pattern as `aspirations-read.sh`)
24. `aspirations-query.sh --goal-status in-progress` returns flat JSON array with `goal_id`, `asp_id`, `source`, `title`, `status` fields
25. `aspirations-query.sh` searches BOTH world and agent queues and REFUSES `--source` with exit 2 (g-115-5214 — it used to accept-and-discard it, so `--source world` and `--source agent` returned byte-identical unions and a caller summing both double-counted; scope client-side on the per-row `source` key instead)
26. `aspirations-query.sh` with no filter flags exits with error (at least one filter required)
27. `_COMPACT_GOAL_KEEP` (daemon SSOT, `mind_api/src/endpoints/aspirations.py`) does NOT include `claimed_by` — comment documents this is intentional (use `aspirations-query.sh` for claim lookups)
28. `core/config/conventions/aspirations.md` script table includes all three `aspirations-query.sh` modes
29. `stop/SKILL.md` Step 3 uses `aspirations-query.sh --goal-status in-progress` (NOT `load-aspirations-compact.sh`)
30. `aspirations-consolidate/SKILL.md` Step 8.9 uses `aspirations-query.sh --goal-field claimed_by` (NOT `aspirations-read.sh --active-compact`)
31. `open-questions/SKILL.md` Phase 3 uses `aspirations-query.sh --goal-field participants user` (NOT `load-aspirations-compact.sh`)
32. **Runtime**: `aspirations-query.sh --goal-status in-progress` output is << 1KB (vs ~238KB for full compact)
33. **Runtime**: `aspirations-query.sh --goal-field participants user` returns goals with `status` field (LLM can post-filter)

## WM. Working Memory Script API

Verifies the dedicated working memory script layer (`wm-*.sh`) with slot_meta timestamps, mid-session pruning, and template init/reset.

### WM1. Script Infrastructure

1. `core/scripts/wm.py` exists with 8 subcommands: set, append, clear, ages, prune, init, reset, clear-identity; the wrappers of item 2 reach the daemon (`/v1/wm/*`)
2. 9 shell wrappers exist: `wm-read.sh`, `wm-set.sh`, `wm-append.sh`, `wm-clear.sh`, `wm-ages.sh`, `wm-prune.sh`, `wm-init.sh`, `wm-reset.sh`, `wm-clear-identity.sh`
3. `wm-init.sh` creates `agents/<agent>/session/working-memory.yaml` with 15 slots + `slot_meta` section
4. `wm-reset.sh` produces template matching `wm-init.sh` but preserves SESSION_IDENTITY_FIELDS (currently `{session_start}`) from the existing WM — distinct message, plus a `preserved:` suffix when any identity field survived the reset. Cleared explicitly only by `wm-clear-identity.sh` at /stop D4.5.
5. `core/config/memory-pipeline.yaml` `slot_types` list has 15 entries including `active_constraints`, `sensory_buffer`, and `known_blockers`
6. `core/config/memory-pipeline.yaml` has `working_memory_pruning` section with `stale_threshold_minutes`, `evict_threshold_minutes`, `array_limits`, `item_stale_minutes`, `protected_slots`

### WM2. Timestamp Tracking

7. `echo '{"summary":"test"}' | wm-set.sh active_context` → `wm-read.sh --json` shows `slot_meta.active_context.updated_at` is non-null ISO timestamp
8. `echo '{"claim":"test"}' | wm-append.sh micro_hypotheses` → appended item has `_item_ts` field with ISO timestamp
9. `wm-read.sh active_context --json` leaves `slot_meta.active_context` as it was: a read writes nothing (`core/config/conventions/working-memory.md`)
10. `wm-ages.sh --json` returns JSON with `minutes_since_update`, `minutes_since_access`, `update_count`, `item_count` per slot

### WM3. Pruning

11. `wm-prune.sh --dry-run` returns JSON with `pruned_items`, `stale_slots`, `evicted_slots` arrays
12. `wm-clear.sh encoding_queue` produces `[]` not `null` (top-level array handling)
13. `wm-clear.sh known_blockers` produces `[]` not `null` (slot array handling)
14. Protected slots (`known_blockers`, `knowledge_debt`) only prune resolved items

### WM4. Skill Migration (No Direct File Access)

15. Grep `.claude/skills/` for `Read agents/<agent>/session/working-memory` returns 0 matches
16. Grep `.claude/skills/` for `Write agents/<agent>/session/working-memory` returns 0 matches
17. Grep `.claude/skills/` for `Edit agents/<agent>/session/working-memory` returns 0 matches
18. Only legitimate `working-memory.yaml` reference: `boot/SKILL.md` cleanup whitelist (filename string, not access)

### WM5. Convention & Documentation

19. `core/config/conventions/working-memory.md` exists with schema, script API, pruning rules
20. `core/config/conventions/session-state.md` has Working Memory Scripts section with `wm-*.sh` table
21. `core/config/convention-index.md` has a `working-memory.md` row (the table moved out of CLAUDE.md 2026-12-18)
22. `CLAUDE.md` Tool Usage section mentions `wm-*.sh` for working memory access

### WM6. Integration (Existing Scripts)

23. `core/scripts/precompact-checkpoint.py` imports `read_wm` from `wm` module (not raw `yaml.safe_load`)
24. `core/scripts/goal-selector.py` imports `read_wm` from `wm` module
25. Both scripts still read `slots.known_blockers` correctly (backward-compatible data paths)

### WM7. Runtime

26. **Runtime**: After Phase -1 init, `wm-ages.sh` shows all slots with `update_count: 0` and null timestamps
27. **Runtime**: After goal execution, `wm-ages.sh` shows `active_context` with `update_count > 0`
28. **Runtime**: Phase 11 calls `wm-prune.sh` and reports pruned items (if any)
29. **Runtime**: After consolidation (Step 5), `wm-read.sh --json` shows clean template state
30. **Runtime**: `slot_meta` survives autocompact (checkpoint saves slots, postcompact restores them)

---

## BF. Aspiration Scope System

### BF1. Schema Foundation
1. `core/config/aspirations.yaml` has `aspiration_scopes` with three tiers: sprint, project, initiative
2. `core/config/aspirations.yaml` has `default_scope: project`
3. Each tier has: `description`, `goal_range`, `research_required`, `archival_min_sessions`, `goal_addition_research`
4. `core/scripts/aspirations.py` `VALID_SCOPES = {"sprint", "project", "initiative"}`
5. `core/scripts/aspirations.py` `validate_aspiration()` accepts optional `scope` — rejects invalid values
6. `core/scripts/aspirations.py` `validate_aspiration()` accepts optional `sessions_active` — must be number
7. The daemon's `complete()` and `complete_intent()` (`mind_api/src/endpoints/aspirations_write.py`) return a MATURITY WARNING when `sessions_active` is below the scope's minimum (project 2, initiative 4: a copy in the code of `archival_min_sessions`; a sprint never warns)

### BF2. Create-Aspiration Integration
8. `create-aspiration/SKILL.md` Step 3.7 (Scope Classification) is after Step 3 (Determine Aspirations), before Step 2.5 (Research)
9. Step 2.5 has scope-dependent depth: sprint SKIP, project+ deep research (full page reads)
10. Step 4a.5 (Plan the Plan) for project+ scope: RESEARCH → BUILD → TEST → INTEGRATION → KNOWLEDGE lifecycle
11. Step 4b scope-based goal ranges: sprint 2-5, project 5-15, initiative first 8-12
12. Step 4b CALIBRATION CHECK for project+: at least 1 research goal, 1 test per build, 1 knowledge goal
13. Step 4c MANDATORY verification for project+: every build/change goal MUST have companion test goal

### BF3. Aspirations Loop Integration
14. Phase -0.5 initializes `aspirations_touched_this_session = set()`
15. Phase 7.6 (Maturity Check) adds depth goals when aspiration completes too quickly for scope
16. Phase 2 ambition check counts small aspirations, logs to evolution-log when >= 3
17. Phase 8.1 increments `sessions_active` once per aspiration per session; `iteration-close.sh` `do_state_update` owns the write (g-001-217)
18. `add` sub-command: sprint → /decompose, project+ → `/create-aspiration from-self --plan`

### BF4. Evolution & Spark Integration
19. `aspirations-evolve/SKILL.md` Step 2 merge check: clusters sprint-scope aspirations by category
20. `aspirations-evolve/SKILL.md` Step 3 passes `default_scope: "project"` for gap analysis
21. `core/config/spark-handlers/sq-013.md` (the sq-013 handler) Step 5.5 quality gate for project+ aspirations (fix/dependency exempt)

### BF5. Runtime
22. **Runtime**: New aspirations have `scope` field set (default: project)
23. **Runtime**: `sessions_active` increments after goal execution
24. **Runtime**: Project-scope aspirations have 5+ goals with research and test companions
25. **Runtime**: Maturity check fires when project-scope aspiration completes in 1 session

---

## BG. Testing Theater Resistance (Verification Quality)

### BG1. Phase 5 Verification Escalation
1. `aspirations/SKILL.md` Phase 5 has "Verification Escalation (empty-checks protocol)" block
2. Block contains three structured questions: Q1 EVIDENCE, Q2 NEGATIVE CHECK, Q3 INTEGRATION SCOPE
3. `all_passed` is set on ALL code paths (no undefined variable): artifact-confirms → true, artifact-fails → false, no-artifact → false
4. Q2 evaluation is gated by `IF all_passed AND Q2 is vague` — already-failed goals skip Q2
5. Verification gap signal writes to `wm-append.sh sensory_buffer` with `verification_gap` key

### BG2. Reflect-Execution Verification Gap Signal
6. `core/config/reflect-modes/outcome-execution.md` (Execution mode) Step 0.5 header says "Four structural checks" (not Three)
7. Signal #4 `verification_gap` exists in the notability gate after signal #3
8. Signal #4 reads sensory_buffer for Phase 5 escalation flags
9. Signal #4 also fires independently when code edits occur without test execution

### BG3. Integration Path Spark Question (sq-015)
10. `spark-questions-read.sh --active` returns sq-015 with status "active"
11. `core/config/spark-handlers/sq-019.md` holds the "Integration Path Coverage Spark Handler" for sq-019, and `aspirations-spark/SKILL.md`'s Question handlers table points to it
12. sq-015 handler step 1 skips non-code goals immediately
13. sq-015 handler uses IF/ELIF/ELSE: create investigation goal / create idea goal / no spark
14. sq-019 is counted as fired only when step 3 or 4 creates a goal

### BG4. Goal Template Verification Hints
15. `core/config/aspirations.yaml` — all templates with `checks: []` have `verification_hint` field
16. Templates with actual checks (research, test_automated, test_regression, documentation, knowledge_encoding, spike) do NOT have `verification_hint`

### BG5. Structural Utilization Feedback
17. `aspirations-execute/SKILL.md` Phase 4.26 does NOT contain "actually helped" text
18. Phase 4.26 guardrail/rb section uses structural check: `item.id appears in retrieval_manifest.influence text`
19. Phase 4.26 tree node section uses same structural pattern (no vague "informed a decision" text)
20. **Runtime**: After 1+ RUNNING session, guardrails show non-zero `times_helpful` or `times_noise`
21. **Runtime**: Phase 5 escalation fires for goals with empty checks and produces structured Q1/Q2/Q3 answers

---

## BH. Tree Utility Tracking

1. `core/config/tree.yaml` `_tree_entry_node` template has `retrieval_count`, `times_helpful`, `times_noise`, `utility_ratio` fields
2. `core/config/tree.yaml` has `pruning` section with `distill_utility_threshold`, `distill_min_retrievals`, `retire_sessions_unused`
3. `core/scripts/tree.py` `apply_defaults()` fills `times_helpful: 0`, `times_noise: 0`, `utility_ratio: 0.0`, `retrieval_count: 0`
4. `core/scripts/tree.py` `cmd_increment()` auto-recomputes `utility_ratio` when `times_helpful`, `retrieval_count`, or `times_noise` change
5. `core/scripts/tree.py` `cmd_batch()` has the same auto-recomputation in its increment branch
6. `tree-read.sh --node <key>` returns utility fields with correct defaults
7. `tree-read.sh --active-content <key>` returns only `## Decision Rules` and `## Verified Values` sections (prefix match)
8. `tree-read.sh --active-content <key>` returns `null` for nodes without those sections
9. `tree-read.sh --distill-candidates` returns leaf nodes with `utility_ratio < threshold AND retrieval_count >= min`
10. `aspirations-execute/SKILL.md` Phase 4.26 has tree node utilization feedback loop (increments `times_helpful` or `times_noise`)
11. `core/config/execute-protocol-digest.md` Step 3 has effort-gated retrieval (`--active-content` for minimal/standard effort)
12. `tree/SKILL.md` has `/tree distill <key>` sub-command
13. the `/tree maintain` procedure (`core/config/tree-modes/maintain.md`) has operation 1.75 DISTILL (low-utility nodes) and 5.5 RETIRE (never-retrieved nodes)
14. `aspirations-consolidate/SKILL.md` Step 6 lists all 8 ops: DECOMPOSE, REDISTRIBUTE, DISTILL, SPLIT, SPROUT, MERGE, PRUNE, RETIRE
15. `aspirations-state-update/SKILL.md` Step 8 has step 8e Decision Rules extraction
16. `aspirations-consolidate/SKILL.md` Step 2 has step 2d.5 Decision Rules during encoding
17. `core/config/reflect-maintain-modes/curate-memory.md` (the Memory mode of `reflect-maintain`) has Step 2.5 (Decision Rule auto-promotion to guardrails) and Step 2.6 (tree node utility curation)
18. `core/config/conventions/decision-rules.md` documents format, when to write, auto-promotion criteria
19. `world/knowledge/archive/` directory exists for distilled/retired node content
20. `core/scripts/tree.py` front matter parser uses counter (not toggle) — body `---` separators do not misfire
21. **Runtime**: `tree-read.sh --validate` returns `valid: true`
22. **Runtime**: After 3+ sessions, some nodes have `utility_ratio > 0` (Phase 4.26 writing back)
23. **Runtime**: `tree-read.sh --distill-candidates` returns candidates once utility data accumulates

---

## BJ. MR-Search Integration (Episode Chaining, Exploration Mode, Temporal Credit)

### Episode Chaining (Priority 1)
1. `core/config/aspirations.yaml` has `episode_chaining` section with `chain_on_outcomes`, `carry_forward_context`, `context_zone_override`
2. `core/config/aspirations.yaml` `chain_on_outcomes` contains only `"failed"` (NOT `"blocked"` or `"surprise_gt_7"` — those were removed as incorrect targets)
3. `core/config/aspirations.yaml` `context_zone_override.tight` is `0` (disabled, not 1)
4. `core/config/aspirations.yaml` has no `max_episodes_per_goal`, neither in the section nor in `modifiable` (removed by g-243-02)
5. `core/config/memory-pipeline.yaml` `slot_types` includes `episode_chain`
6. `core/config/memory-pipeline.yaml` `working_memory_slots` has `episode_chain` template with `goal_id`, `max_episodes`, `current_episode`, `episodes` array
7. `core/config/conventions/goal-schemas.md` has "Episode Chaining Fields" section with `episode_history` schema
8. `aspirations-execute/SKILL.md` has Phase 4-chain between Phase 4-post and Phase 4.0
9. `aspirations-execute/SKILL.md` Phase 4-chain has infrastructure guard: `IF result is INFRASTRUCTURE_UNAVAILABLE or RESOURCE_BLOCKED → chain_trigger = false`
10. `aspirations-execute/SKILL.md` Phase 4-chain clears stale episode chain in ELSE branch (success or no-chain path)
11. `aspirations-state-update/SKILL.md` Step 8 has episode chain encoding block that reads `episode_history` from context (not via nonexistent script)
12. **Runtime**: IF a goal failed during the test AND context_zone was normal or fresh:
    Check: journal mentions "EPISODE CHAIN" with attempt count
    Check: goal has `episode_history` field with at least 2 entries
    Check: working memory `episode_chain` is null after goal completes (cleaned up)
    Check: tree node has episode progression content (approach evolution encoded)

### Exploration Mode (Priority 3)
13. `core/config/aspirations.yaml` has `exploration_mode` section with `auto_designate_below_capability`, `max_exploration_fraction`, `shield_from`, `retain_in`
14. `core/config/aspirations.yaml` `modifiable` has `auto_designate_below_capability` and `max_exploration_fraction` with bounds
15. `core/config/conventions/goal-schemas.md` has "Execution Mode Field" section documenting `execution_mode`: `"standard"` | `"exploration"`
16. `aspirations-select/SKILL.md` Phase 2.5 has exploration mode auto-designation block that reads `exploration_mode` config
17. `aspirations-select/SKILL.md` Phase 2.5 auto-designation checks session exploration fraction cap before designating
18. `aspirations-state-update/SKILL.md` Step 5 has exploration mode gate: skips `accuracy_drop` and `consecutive_losses` triggers
19. `aspirations-state-update/SKILL.md` Step 8.8 adds `exploration_mode: true` to imp@k snapshot when applicable
20. **Runtime**: IF any goal was executed in a category with capability_level < 0.30:
    Check: goal has `execution_mode: "exploration"` set
    Check: journal does NOT show evolution triggers firing for that goal's failure
    Check: tree node was still updated despite exploration outcome (knowledge retained)

### Reflection Quality Tracking (Priority 2)
21. `core/config/meta.yaml` `reflection_strategy` initial state has `reflection_quality_log: []`
22. `core/config/meta.yaml` `reflection_quality_log` comment says entries are `{reflection_id, downstream_goal, helpful}` (matches what Phase 4.26 writes)
23. `core/config/meta.yaml` `reflection_strategy` has `reflection_effectiveness_by_type` with execution/hypothesis/spark keys, each with `total`, `effective`, `rate`
24. `core/config/spark-lesson-digest.md` § reasoning-bank (aspirations-spark Phase 6.5 reasoning bank creation) includes `source_reflection_id` field
25. `core/config/spark-lesson-digest.md` § guardrail (aspirations-spark Phase 6.5 guardrail creation) includes `source_reflection_id` field
26. `aspirations-execute/SKILL.md` Phase 4.26 has reflection quality tracking block that reads `source_reflection_id` from items
27. `aspirations-execute/SKILL.md` Phase 4.26 reflection quality write uses read → append → `meta-set.sh` pattern (NOT `--append` flag which doesn't exist)
28. `reflect/SKILL.md` Step 0.3 has reflection quality-driven depth allocation; `reflect-triggers.py` `types_with_data` keeps the `total >= 3` guard (prevents penalizing types with no data)
29. `reflect/SKILL.md` Step 5.8 consolidation uses `helpful` field (NOT `led_to_improvement`) and derives type from `reflection_id`
30. `core/config/conventions/meta-strategies.md` integration table includes Step 5.8 and Phase 4.26 rows
31. **Runtime**: IF any reasoning bank entry was created AND later retrieved as helpful:
    Check: `meta/reflection-strategy.yaml` `reflection_quality_log` has at least one entry
    Check: entry has `reflection_id`, `downstream_goal`, `helpful` fields (no other schema)

### Temporal Credit Propagation (Priority 4)
32. `core/config/conventions/experience.md` has "Temporal Credit Fields" section with `enabled_by` and `temporal_credit` schema
33. `core/config/conventions/experience.md` notes that `source_reflection_id` belongs on reasoning bank/guardrail records (NOT experience records)
34. `aspirations-execute/SKILL.md` has Phase 4.27 (Causal Enabler Scan) positioned AFTER Phase 4.26 (not before — helpfulness data must be available)
35. `aspirations-execute/SKILL.md` Phase 4.27 applies structural helpfulness criteria (same test as Phase 4.26, not a separate flag)
36. `aspirations-execute/SKILL.md` Phase 4.25 experience JSON includes `enabled_by: []` and `temporal_credit: 0.0` fields
37. `aspirations-state-update/SKILL.md` Step 8.9 propagates credit with `gamma = 0.9` discount per temporal distance unit
38. `aspirations-state-update/SKILL.md` Step 8.9 has minimum credit threshold (`> 0.01`) to avoid noise
39. `reflect-on-self/SKILL.md` (Patterns mode) Step 3 has "Enabling Strategy Detection" subsection; its `enabling-experiences.py` filters experiences by `temporal_credit > 0.1`
40. `reflect-on-self/SKILL.md` (Patterns mode) enabling strategies have `strategy_type: "enabling"` (distinct from direct strategies)
41. **Runtime**: IF a goal succeeded using retrieved items from a prior goal's execution:
    Check: experience record has `enabled_by` with at least one entry
    Check: enabler entry has `experience_id`, `relationship`, `temporal_distance`
    Check: enabler experience record has `temporal_credit > 0`

### Relative Advantage Scoring (Priority 5)
42. `aspirations-state-update/SKILL.md` Step 8.10 reads from `meta-read.sh improvement-velocity.yaml` (NOT from experience records)
43. `aspirations-state-update/SKILL.md` Step 8.10 requires `>= 3` similar snapshots before computing advantage
44. **Runtime**: IF 3+ goals completed in the same category:
    Check: experience records have `relative_advantage` field set

### Adaptive Reflection Depth (Priority 6)
45. `core/config/meta.yaml` `reflection_strategy` has `adaptive_depth` with `scale_on_surprise`, `scale_on_chain_length`, `scale_on_importance`, `max_depth_multiplier`
46. `reflect-triggers.py` reports the adaptive depth multiplier as `no_goal_context` without goal flags (skipped in `--full-cycle`)
47. `reflect-triggers.py` adaptive depth uses `min()` to cap at `max_depth_multiplier` for each scaling factor

### Known Design Limitations (verify these are NOT bugs)
48. `reflection_effectiveness_by_type` only tracks spark reflections (Phase 6.5 tags artifacts). Hypothesis and execution reflection sub-skills do not yet tag their artifacts with `source_reflection_id` — this is a known limitation, not a bug. Step 0.3 (via `reflect-triggers.py`) guards against this with `total >= 3`.
49. Episode chaining only fires on `"failed"` outcomes. Infrastructure failures (`INFRASTRUCTURE_UNAVAILABLE`, `RESOURCE_BLOCKED`) are explicitly excluded — Phase 4.0's blocker protocol handles those.
50. Episode chaining's runtime max is `context_zone_override[zone]` read live from `context-budget.json` each iteration. `max_episodes_per_goal`, which nothing read, was removed by g-243-02.

---

## BI. Cognitive Judgment Quality

1. `.claude/rules/verify-before-assuming.md` has 4 rules: multi-signal, cost-proportional, infrastructure-specific, silent failure awareness
2. `core/config/conventions/negative-conclusions.md` documents verification tiers, independent signals, silent failure catalog
3. `core/config/conventions/infrastructure.md` "Verify Before Assuming" section title says "Infrastructure Rules" and cross-references `negative-conclusions.md`
4. `aspirations-execute/SKILL.md` Phase 4.0 has negative conclusion gate before CREATE_BLOCKER with `required_signals = 2`
5. `aspirations-execute/SKILL.md` Phase 4.0 negative conclusion gate has retry guard (`AND NOT retry_attempted`) preventing infinite loop
6. `aspirations-execute/SKILL.md` Phase 4.0 has contradiction path (infra up but skill fails after retry → skip blocker, proceed)
7. `aspirations/SKILL.md` Phase 5 Q2 is a hard gate: if agent names a failure mode but didn't check, must check now
8. `aspirations/SKILL.md` Phase 5 Q2 hard gate can block completion (set `all_passed = false`) if named check fails
9. `aspirations/SKILL.md` Phase 9.7 has Q4 conclusion audit: re-verify stale blocking conclusions, flag weak evidence
10. `core/config/memory-pipeline.yaml` has `conclusions` in `slot_types` list and `max_slots: 16`
11. `core/scripts/wm.py` has `conclusions` in both `ARRAY_SLOTS` and `DEFAULT_SLOT_TYPES`
12. `core/config/conventions/working-memory.md` documents `conclusions` slot
13. `aspirations-consolidate/SKILL.md` Step 2.7 sweeps conclusions for judgment quality stats and encodes lessons inline
14. `aspirations-consolidate/SKILL.md` Step 2.7 encodes wrong-conclusion lessons directly to tree (not queued — would be lost on wm-reset)
15. **Runtime**: Working memory has `conclusions: []` slot after init/reset
16. **Runtime**: After a session with infrastructure interactions, `conclusions` slot contains entries with evidence and weights

---

## BK. First-Principles Thinking

1. `.claude/rules/first-principles.md` exists with "When To Apply" scope limiter and 4 numbered rules
2. `.claude/rules/first-principles.md` has "Anti-patterns" section including "Applying first-principles to trivial/routine goals"
3. `core/config/spark-questions.yaml` `seed_candidates` has `sq-c07` with `category: first_principles`
4. `core/config/spark-questions.yaml` `initial_state.candidates` has matching `sq-c07` with identical text
5. `core/config/meta.yaml` `improvement_instructions` initial state has "## First-Principles Analysis (When Warranted)" section
6. `core/config/meta.yaml` improvement instructions first-principles section has "Apply when System 2 is active" guard
7. `aspirations-execute/SKILL.md` episode chain mini-reflection says "four questions" (not "three")
8. `aspirations-execute/SKILL.md` question 4 mentions "Strip to ground truth and rebuild approach"
9. `core/config/reflect-modes/outcome-hypothesis-2.md` (Hypothesis mode) Step 7 has first-principles escalation gated by `root cause is "model-error" or "overconfidence"`
10. `core/config/reflect-modes/outcome-hypothesis-2.md` (Hypothesis mode) first-principles escalation step 4 says "this becomes the guardrail/reasoning bank content"
11. **Runtime**: IF `meta/improvement-instructions.md` exists (agent has booted):
    Check: file retains "First-Principles Analysis" section (not removed by agent evolution)
12. **Runtime**: IF any hypothesis was reflected with root cause "model-error" or "overconfidence":
    Check: journal or reasoning bank entry references inherited assumptions or first-principles analysis

---

## BL. SkillNet Integration (Relation Graph, Quality Evaluation, Experience Mining)

### BL1. Skill Relation Graph

1. `core/config/skill-relations.yaml` exists with `config.relation_types` defining 4 types: similar_to, compose_with, belong_to, depend_on
2. `core/config/skill-relations.yaml` `config` section has `co_invocation_log_cap` and `discover_min_co_occurrences` (single source of truth for script thresholds)
3. `core/config/skill-relations.yaml` `relations` list has entries for all sub-skill belong_to relations (aspirations-execute→aspirations, reflect-on-outcome→reflect, etc.)
4. `core/config/skill-relations.yaml` `relations` list has compose_with chains for boot→prime→aspirations and aspirations-execute→aspirations-spark→aspirations-state-update
5. `core/config/skill-relations.yaml` has `initial_state` section with `forged_relations: []` and `co_invocation_log: []`
6. `core/scripts/skill-relations.sh` exists and delegates to `skill-relations.py`
7. `core/scripts/skill-relations.py` exists with subcommands: read, add, co-invoke, discover
8. `core/scripts/skill-relations.py` reads `co_invocation_log_cap` and `discover_min_co_occurrences` from config (not hardcoded)
9. Bash: `skill-relations.sh read --composable boot` → returns JSON array containing prime and aspirations
10. Bash: `skill-relations.sh read --similar research-topic` → returns JSON array containing replay
11. Bash: `skill-relations.sh read --similar replay` → returns same relation (symmetric lookup works)
12. `core/scripts/init-world.sh` creates `world/skill-relations.yaml` with initial state

### BL2. Five-Dimension Skill Quality Evaluation

13. `core/config/conventions/skill-quality.md` exists with dimension table (Safety, Completeness, Executability, Maintainability, Cost-awareness)
14. `core/config/conventions/skill-quality.md` documents `skill-evaluate.sh` script API (score, read, report, underperforming)
15. `core/scripts/skill-evaluate.sh` exists and delegates to `skill-evaluate.py`
16. `core/scripts/skill-evaluate.py` exists with subcommands: score, read, report, underperforming
17. `core/scripts/skill-evaluate.py` `DIMENSIONS` list has exactly 5 entries matching convention file
18. `core/scripts/skill-evaluate.py` `GRADE_MAP` maps good→1.0, average→0.5, poor→0.0
19. `core/scripts/skill-evaluate.py` reads weights from `meta/skill-quality-strategy.yaml` (not hardcoded)
20. `core/scripts/skill-evaluate.py` evaluation entries use key `"overall"` for weighted aggregate score
21. Bash: `skill-evaluate.sh report` → returns JSON with `skills`, `summary`, `alerts` structure
22. `core/config/meta.yaml` `strategy_schemas` has `skill_quality` entry with `file: "meta/skill-quality-strategy.yaml"`
23. `core/config/meta.yaml` `initial_state` has `skill_quality_strategy` with `dimension_weights` summing to 1.0
24. `core/scripts/meta-init.py` `FILE_MAP` has `skill_quality_strategy` entry
25. `core/scripts/init-meta.sh` creates `meta/skill-quality.yaml` with `{last_updated: null, skills: {}}`
26. `core/config/convention-index.md` has a `skill-quality.md` row (the table moved out of CLAUDE.md 2026-12-18)
27. `core/config/architecture-reference.md` Core Systems table has `Skill quality` row (moved out of CLAUDE.md by g-353-151)

### BL3. Skill Quality Integration in Aspirations Loop

28. `aspirations-state-update/SKILL.md` has Step 8.76 (Skill Quality Assessment) between Steps 8.75 and 8.8
29. `aspirations-state-update/SKILL.md` Step 8.76 calls `skill-quality-score.sh score` with the execution signals and `--cost-awareness`
30. `aspirations-state-update/SKILL.md` Step 8.76 skips for routine outcomes and goals with no linked skill
31. `aspirations-state-update/SKILL.md` description includes "Step 8.76 Skill Quality Assessment"

### BL4. Experience-to-Skill Mining

32. `core/config/skill-gaps.yaml` has `experience_mining` section with `min_cluster_size`, `scan_window_days`, `max_gaps_per_scan`
33. `core/config/skill-gaps.yaml` has `quality_thresholds` section with `retirement_floor`, `review_floor`, `dimension_floor`, `min_evaluations`
34. `aspirations-consolidate/SKILL.md` has Step 7.5 (Experience-to-Skill Mining) between Steps 7 and 8
35. `aspirations-consolidate/SKILL.md` Step 7.5 references `experience_mining.max_gaps_per_scan` cap
36. `aspirations-consolidate/SKILL.md` Step 8 (Skill Health Report) calls `skill-evaluate.sh report`, `skill-relations.sh discover`, `skill-analytics.sh recommendations`
37. `aspirations-consolidate/SKILL.md` description includes "experience-to-skill mining"

### BL5. Automated Skill Curation

38. `aspirations-evolve/SKILL.md` has Step 9.5 (Skill Curation) between forge check and Pattern Signature Calibration
39. `aspirations-evolve/SKILL.md` Step 9.5 calls `skill-evaluate.sh underperforming`
40. `aspirations-evolve/SKILL.md` Step 9.5 distinguishes forged skills (retire/improve) from base skills (flag for user)
41. `aspirations-evolve/SKILL.md` description includes "skill curation"

### BL6. Dynamic Skill Routing

42. `core/scripts/goal-selector.py` has `SKILL_QUALITY_PATH` constant pointing to `meta/skill-quality.yaml`
43. `core/scripts/goal-selector.py` has `skill_affinity` criterion (criterion #12) that reads from `meta/skill-quality.yaml`
44. `core/scripts/goal-selector.py` `skill_affinity` defaults to 0 (neutral) when skill has no evaluations
45. `core/config/meta.yaml` `initial_state.goal_selection_strategy.weights` has `skill_affinity: 0.4`
46. Bash: `goal-selector.sh select 2>/dev/null | python3 -c "import sys,json; d=json.load(sys.stdin); print('OK' if not d or 'skill_affinity' in d[0].get('raw',{}) else 'MISSING')"` → verify skill_affinity appears in raw output
47. `decompose/SKILL.md` has "Skill Inference Refinement (Relation Graph)" section after Skill Inference Table
48. `decompose/SKILL.md` refinement calls `skill-relations.sh read --composable` and `skill-substitute.sh --skill`
49. `core/scripts/skill-substitute.py` reads `skill-relations.sh read --similar` and `skill-evaluate.sh read --all --summary` for the quality comparison

### BL7. Co-Invocation Logging

50. `aspirations-execute/SKILL.md` has Phase 4.28 (Skill Co-Invocation Logging) between Phases 4.27 and 4.5
51. `aspirations-execute/SKILL.md` Phase 4.28 calls `skill-coinvoke-goal.sh` with goal and skill args, and the script calls `skill-relations.sh co-invoke` with goal and skills args
52. `skill-coinvoke-goal.py` (Phase 4.28) only logs when 2+ skills were involved

### BL8. Forge-Skill Dedup Enhancement

53. `forge-skill/SKILL.md` Constraints section mentions `skill-relations.sh read --similar` for dedup check
54. `forge-skill/SKILL.md` dedup constraint says to "strengthen that skill or register a compose_with relation instead"

### BL9. Skill Analytics

55. `core/scripts/skill-analytics.sh` exists and delegates to `skill-analytics.py`
56. `core/scripts/skill-analytics.py` exists with subcommands: reuse-report, co-invocation, coverage, recommendations, trend
57. `core/scripts/skill-analytics.py` reads evaluation scores using key `"overall"` (matches skill-evaluate.py writer)
58. Bash: `skill-analytics.sh reuse-report` → returns JSON with `skills` and `summary` structure
59. Bash: `skill-analytics.sh recommendations` → returns JSON with `forge`, `retire`, `improve`, `substitute` arrays

### BL10. Cross-Script Data Consistency

60. `skill-evaluate.py` writes entries with key `"overall"` — `skill-analytics.py` reads `"overall"` — `goal-selector.py` reads `aggregate.overall` — ALL match
61. `skill-relations.py` writes to `world/skill-relations.yaml` under `forged_relations` and `co_invocation_log` — `skill-analytics.py` reads same keys
62. `core/config/meta.yaml` transfer section `exportable_strategies` includes `skill_quality.dimension_weights` and `skill_quality.learned_relations`
63. `core/config/conventions/meta-strategies.md` file layout table includes `meta/skill-quality-strategy.yaml`

### BL11. Runtime

64. **Runtime**: IF agent ran 5+ goals after SkillNet deployment:
    Bash: `skill-evaluate.sh report` → verify `total_skills_evaluated > 0` (Phase 8.76 fired)
    Check: `meta/skill-quality.yaml` has entries under `skills` with `evaluations[]` and `aggregate`
65. **Runtime**: IF consolidation ran:
    Check: `world/skill-relations.yaml` `co_invocation_log` has entries (Phase 4.28 fired)
    Check: journal mentions "Skill Health Report" or "skill-evaluate" (Step 8 used new scripts)
66. **Runtime**: IF evolve Step 9.5 ran:
    Check: journal mentions "SKILL CURATION" or "underperforming" if any skills below threshold
67. **Runtime**: Bash: `goal-selector.sh select 2>/dev/null` → verify `raw.skill_affinity` present on each result

---

## BM. External Path Resolution (guard-080)

### BM1. No Local world/ or meta/ at Repo Root
1. `ls -d world/ 2>/dev/null` at project root returns nothing (directory must not exist)
2. `ls -d meta/ 2>/dev/null` at project root returns nothing (directory must not exist)
3. `.gitignore` contains `/world/` and `/meta/` entries (safety net)

### BM2. Auto-Detect When MIND_AGENT Unset
4. `MIND_AGENT= python3 -c "from _paths import WORLD_DIR; print(WORLD_DIR)"` (from core/scripts/) prints the external OneDrive path, NOT PROJECT_ROOT/world
5. `MIND_AGENT= bash -c "source core/scripts/_paths.sh && echo $WORLD_DIR"` prints the external path
6. Neither command produces stderr warnings (hooks call these hundreds of times per session)

### BM3. Normal Resolution With MIND_AGENT Set
7. `MIND_AGENT=alpha python3 -c "from _paths import WORLD_DIR; print(WORLD_DIR)"` prints the external path
8. `MIND_AGENT=alpha bash -c "source core/scripts/_paths.sh && echo $WORLD_DIR"` prints the external path

### BM4. Script and Pseudocode Hygiene
9. `grep -rn 'mkdir.*world/' .claude/skills/` returns zero matches using bare `world/` (all use `$WORLD_DIR`)
10. `grep -rn 'PROJECT_ROOT.*world' core/scripts/` matches only `_paths.sh` and `_paths.py` fallback lines (no other script constructs world paths from PROJECT_ROOT)
11. `.claude/settings.json` deny rules include patterns matching the actual external directory name (not just `*/world/*`)

---

## BN. Proactive Escalation (User Notification for Extended Blocks)

### BN1. Config
1. `core/config/aspirations.yaml` has `proactive_escalation:` section with `blocker_age_hours: 2`, `b7_notify: true`, `circuit_breaker_notify: true`
2. `core/config/aspirations.yaml` `modifiable:` has `proactive_escalation.blocker_age_hours: {min: 1, max: 8, default: 2}`

### BN2. Integration Points
3. `.claude/skills/aspirations/SKILL.md` has Step B7.1 with "Notify the user" BEFORE `interruptible-sleep.sh` (not after)
4. `.claude/skills/aspirations/SKILL.md` Phase 5.5 circuit breaker has "Notify the user" AFTER board-post and BEFORE defer
5. `.claude/skills/aspirations-precheck/SKILL.md` Phase 0.5b.1: `blocker-escalation-due.sh --resolve` ages blockers for notification AFTER its resolution pass and single `known_blockers` write
6. All three "Notify the user:" invocations use `category: blocker` (not a different category)

### BN3. Cooldown Tracking
7. `core/config/conventions/handoff-working-memory.md` documents `proactive_escalation_log` WM slot with `blocker_id` + `sent_at` schema
8. Step B7.1 uses synthetic `blocker_id: "_all_blocked"` (not a real blocker ID)
9. Phase 0.5b.1 uses actual `blocker.blocker_id` from `known_blockers` entries
10. Phase 5.5 circuit breaker does NOT use the `proactive_escalation_log` (natural cooldown via counter reset + defer)
11. `core/config/conventions/infrastructure.md` has "Proactive Escalation Protocol" section with three-point integration table

### BN4. Runtime
12. **Runtime**: After B7 fires, `wm-read.sh proactive_escalation_log` should contain `{"blocker_id":"_all_blocked","sent_at":"..."}` entry
13. **Runtime**: After a blocker persists > 2 hours, `wm-read.sh proactive_escalation_log` should contain an entry matching that blocker's ID
14. **Runtime**: Circuit breaker notification email subject contains the failing goal's title

---

## BO. Dependency Timeout (blocked_by Fail-Open on dead or missing dependencies only)

### BO1. Config
1. `core/config/aspirations.yaml` has `dependency_timeout_hours: 48` in `multi_agent:` section
2. `core/config/aspirations.yaml` has `multi_agent.dependency_timeout_hours: {min: 12, max: 168, default: 48}` in `modifiable:`
3. `core/config/aspirations.yaml` `_common_fields:` has `blocked_since: null` immediately after `blocked_by: []`

### BO2. Schema
4. `core/config/conventions/goal-schemas.md` documents `blocked_since`, and that a missing stamp keeps the goal blocked (fail-closed since g-115-1344)
5. `core/config/conventions/goal-schemas.md` `blocked_since` entry names the daemon's `add`, `add_goal` and `update_goal`, and `cmd_update_goal`, as auto-setters

### BO3. Auto-Management (aspirations.py)
6. `mind_api/src/endpoints/aspirations.py` `_COMPACT_GOAL_KEEP` set (daemon SSOT since g-115-2499) includes `"blocked_since"`
7. `core/scripts/aspirations.py` `cmd_update_goal()` — after `goal[field] = value`, if `field == "blocked_by"` and value is truthy, sets `blocked_since` if not already set
8. `core/scripts/aspirations.py` `cmd_update_goal()` — if `field == "blocked_by"` and value is falsy, clears `blocked_since` to `None`
9. The daemon's `add_goal()` (`mind_api/src/endpoints/aspirations_write.py`) — before lock, if goal has `blocked_by` and no `blocked_since`, auto-sets it
10. The daemon's `add()` (same file) — before validation, iterates goals and auto-sets `blocked_since` for any with non-empty `blocked_by`
10a. The daemon's `update_goal()` (same file) keeps the same two cascades as items 7 and 8; `update_aspiration()`, which replaced `cmd_update`, sets no `blocked_since`
11. `core/scripts/aspirations.py` `_clear_stale_blockers()` — when `blocked_by` becomes empty (all deps resolved), clears `blocked_since` to `None`

### BO4. Timeout Enforcement (goal-selector.py)
12. `core/scripts/goal-selector.py` `collect_candidates()` signature includes `dependency_timeout_hours=None`
13. `core/scripts/goal-selector.py` `collect_candidates()` blocked_by check uses `hours_since(goal.get("blocked_since"))` and the live set (g-115-1344) — if `dep_age is None or dep_age <= dependency_timeout_hours or live_unmet`: skip (blocked); else (aged, and every unmet dependency dead or orphaned): fall through (fail-open)
14. `core/scripts/goal-selector.py` `collect_blocked()` signature includes `dependency_timeout_hours=None`
15. `core/scripts/goal-selector.py` `collect_blocked()` dependency check — if `dep_age is not None and dep_age > dependency_timeout_hours and not live_unmet`: pass (not blocked); else: report as dependency-blocked. Logic is the exact complement of collect_candidates (symmetry requirement)
16. `core/scripts/goal-selector.py` `cmd_select()` loads `dependency_timeout_hours` from config and passes to both `collect_candidates()` calls and the `collect_blocked()` call
17. `core/scripts/goal-selector.py` `cmd_blocked()` loads `dependency_timeout_hours` from config and passes to `collect_blocked()`

### BO5. Proactive Escalation
18. `.claude/skills/aspirations-precheck/SKILL.md` has Phase 0.5b.2 "Dependency Timeout Escalation" section
19. Phase 0.5b.2 uses 75% of `dependency_timeout_hours` as escalation threshold (default 36h)
20. Phase 0.5b.2 differentiates: user-needed root cause → notify user; agent-resolvable → boost priority to HIGH

### BO6. Runtime
21. **Runtime**: A goal with `blocked_by: ["g-XXX-YY"]` and `blocked_since` set 49 hours ago appears in `goal-selector.sh select` output only when `g-XXX-YY` has ended without completing or does not exist (expired, fail-open). While `g-XXX-YY` is still open (pending, in-progress or blocked) the goal stays out of `select` and `collect_blocked()` reports it as dependency-blocked (fail-closed, g-115-1344). Corrected 2026-12-06 (bravo): this item used to say any 49-hour block appears in `select`.
22. **Runtime**: A goal with `blocked_by: ["g-XXX-YY"]` and `blocked_since` set 10 hours ago should NOT appear in `goal-selector.sh select` output (still blocked)
23. **Runtime**: A goal with `blocked_by: ["g-XXX-YY"]` and NO `blocked_since` field should NOT appear in `goal-selector.sh select` output (missing timestamp = stays blocked, fail-closed since g-115-1344)
24. **Runtime**: After `aspirations-update-goal.sh <goal-id> blocked_by '["g-001-01"]'`, the goal should have a non-null `blocked_since` timestamp
25. **Runtime**: After `aspirations-update-goal.sh <goal-id> blocked_by '[]'`, the goal's `blocked_since` should be `null`

---

## BP. Session-47 Backoff Health-Check Fixes

Covers the mechanics added in the fuzzy-crafting-noodle plan (2026-04-17) to
prevent the "backoff silently disables framework health checks" failure mode.

### BP1. Capability-Gate STOPWORDS
1. `core/scripts/capability-gate.py` `_STOPWORDS` contains the high-collision
   state-change set: `new, old, create, update, delete, add, remove, change,
   modify, reset, rotate, refresh, restart, replace, keep, same, different,
   current, previous, next, prior, latest, initial, final` (plus verb tense
   variants: created, updated, deleted, added, removed, changed, modified,
   rotated, refreshed, restarted, replaced, kept).
2. Inline comment above the state-change block references the session-47
   false positive (keyword `new` matching add-npc-task).
3. **Regression test**: `capability-gate.sh --failure-reason "SSH host key
   mismatch new ED25519 fingerprint" --intended-participants user` returns
   matches that EXCLUDE add-npc-task and INCLUDE access-efs-data (triggers
   contain `known_hosts`, `ssh`, or `host-key-rotation`).

### BP2. Blocker-Recheck HUMAN_ONLY Types
4. `core/scripts/blocker-recheck.py` defines
   `HUMAN_ONLY_BLOCKER_TYPES = {"security-trust", "credentials-required",
   "physical-hardware", "user_action"}`.
5. The blocker loop short-circuits with `continue` BEFORE the participants
   check when `b.get("type")` is in that set. No capability-gate keyword
   match can auto-clear a blocker of these types.
6. **Regression test**: a synthetic blocker with `type: security-trust` and
   a failure_reason that strongly matches any skill returns `rechecked: 0`
   when fed to `blocker-recheck.sh --apply`.

### BP3. Idle-Tick Light-Precheck Cap
7. `core/scripts/idle-tick.sh` defines `LIGHT_PRECHECK_CAP=600` (10 minutes).
8. When `REMAINING > LIGHT_PRECHECK_CAP`: directive emits
   `SLEEP_DURATION=600` and `CHECKPOINT_SLEEP=1`.
9. When `REMAINING <= LIGHT_PRECHECK_CAP`: directive emits
   `SLEEP_DURATION=REMAINING` and `CHECKPOINT_SLEEP=0`.
10. Directive text includes both fields in a format the aspirations loop
    Phase -0.5e can parse.

### BP4. Interruptible-Sleep Wake-on-Signal
11. `core/scripts/interruptible-sleep.sh` checks `stop-loop` and
    `stop-requested` (exit 0) AND `blocker-cleared`, `pq-resolved` (exit 2)
    on every iteration.
12. When `blocker-cleared` or `pq-resolved` is detected, the signal file is
    CONSUMED (`rm -f`) before exit. Exit code 2.
13. File header documents exit codes: 0 = natural/stop, 1 = bad args,
    2 = wake-on-signal.
14. Header includes WRITER STATUS block naming the two wire-up locations
    (known_blockers resolution transition; pq status → resolved path).
15. **Known gap**: until writers are added (see goal under asp-240), the
    exit-2 path is dead code. A passing BP4 run does NOT imply wake-on-signal
    works end-to-end.

### BP5. Aspirations Phase -0.5e Checkpoint-Aware Branch
16. `.claude/skills/aspirations/SKILL.md` Phase -0.5e IF branch parses
    `CHECKPOINT_SLEEP` from the directive and writes it to WM slot
    `last_checkpoint_sleep`.
17. ELSE branch reads `last_checkpoint_sleep` and branches on
    `checkpoint_flag == "1" AND remaining_seconds > 60` → light-precheck
    pass; else → residual inline-sleep or expired.
18. Light-precheck body invokes ONLY scripts that exist in core/scripts/:
    `session-signal-exists.sh stop-requested` and
    `blocker-recheck.sh --max-age-hours {N} --apply`. No call to
    `aspirations-precheck.sh` (does not exist).
19. CRITICAL comment in the light-precheck body warns against reintroducing
    the `aspirations-precheck.sh` phantom calls.
20. When light-precheck clears all blockers, both `blocked_sleep_until` and
    `last_checkpoint_sleep` WM slots are nulled before falling through.
21. When blockers persist, C2 proactive heartbeat notification fires subject
    to `proactive_escalation_log` cooldown, then re-enters backoff with
    `min(remaining_seconds, 600)`.
22. Residual inline-sleep branch handles exit code 2 from
    `interruptible-sleep.sh` by nulling both WM slots (wake-on-signal path).

### BP6. Maintain Primitive
23. `.claude/skills/aspirations-execute/SKILL.md` has a "Maintain Goals" section
    under Cognitive Primitives.
24. Maintain template sets `status: completed`, `started` and `completed_date`
    to current ISO timestamp, `category: framework-maintenance`,
    `skill: null`, `participants: ["agent"]`.
25. Template description pattern: "Inline framework correction during
    {triggering_context}: {what was wrong}\n\nFix applied: {what}\n\nLesson
    encoded: {guard-ID / rb-ID / rule-path}".
26. CLAUDE.md Cognitive Primitives section lists Maintain alongside Unblock,
    Investigate, Idea (drift-check point).

### BP7. Populated Triggers on Access-\* Skills
27. `grep -l '^triggers:\s*\[\]' .claude/skills/*/SKILL.md` returns zero
    matches. Every skill has a populated `triggers:` list.
28. `access-efs-data` triggers include at least: `efs-ssh`, `known_hosts`,
    `ssh`, `host-key-rotation` (the keywords that discriminated the session-47
    misdiagnosis).
29. `access-email` triggers include at least: `email`, `send-info-alert`,
    `send-error-alert` (failure reasons routing to email infra).

### BP8. Probe-Canonicality Rule + Cross-References
30. `.claude/rules/probe-with-canonical-code-path.md` exists and lists
    efs-ssh.sh / aws-exec.sh / operator-api.sh anti-pattern examples.
31. `world/conventions/capability-routing.md` remote-storage SSH row references
    `guard-147 / rb-246` (NOT rb-226 — that's an unrelated defensive-layers
    entry).
32. `world/guardrails.jsonl` guard-147 `action_hint` cross-links rb-225 and
    rb-246 (NOT rb-226).
33. `world/reasoning-bank.jsonl` contains rb-246 with title starting
    "Non-canonical probes produce false-positive blockers".

### BP9. Runtime
34. **Runtime**: Fresh `interruptible-sleep.sh 10 &` followed by
    `touch agents/<agent>/session/blocker-cleared` exits with code 2 within 2s
    and removes the signal file.
35. **Runtime**: `idle-tick.sh` with `blocked_sleep_until` set 25 minutes
    out emits a directive containing `SLEEP_DURATION=600` and
    `CHECKPOINT_SLEEP=1`.
36. **Runtime**: `capability-gate.sh --failure-reason "the new user needs
    created access to the service" --intended-participants user` returns
    `match_count: 0` for the state-change words (`new`, `created`) —
    remaining tokens alone should not match agent skills.
37. **Runtime**: `blocker-recheck.sh --apply` against a WM state with one
    security-trust blocker returns `rechecked: 0` and leaves the blocker
    untouched.

## BQ. Zero-Count Gate + Debt-Closure Classifier Override (rb-245 + session-48)

Extensions of the capability-gate pattern (rb-229) to statistical/audit
negations, and the first semantic override on the routine/deep classifier.

### BQ1. New Scripts Exist
1. `core/scripts/zero-count-gate.py` exists, has `#!/usr/bin/env python3`, and defines `_TRIGGER_PATTERNS` with at least 9 regex patterns
2. `core/scripts/jsonl-field-probe.py` exists, has `#!/usr/bin/env python3`, and exits 0 always (diagnostic contract, not a gate)
3. `core/scripts/backfill-closes-knowledge-debt.py` exists with a `--require-tree-node` filter that skips debts not resolving to real tree nodes
4. `core/scripts/audit-schema-gate.py` is recognized as a complementary (pre-audit) sibling — both gates cite rb-245; zero-count-gate triggers on claim-text phrases while audit-schema-gate triggers on explicit field-name arguments

### BQ2. Zero-Count Gate Contract
5. `py core/scripts/zero-count-gate.py --claim-text "98% of records have times_triggered=0"` exits `1` with `would_block=true` (no probe)
6. Same claim with `--file-probed <path> --field-probed <name> --probe-result found` exits `0` with `would_block=false`
7. Same claim with `--probe-result missing` exits `1` (schema drift detected)
8. Non-negation text (`"The deploy succeeded"`) exits `0` (no-op, `trigger_matched=null`)
9. Any claim with `--override "<justification>"` exits `0` and writes `[zero-count-gate] override applied: ...` to stderr
10. Internal errors fail-open (exit 0) with `gate_error` populated in the JSON output

### BQ3. Field-Probe Helper Contract
11. `py core/scripts/jsonl-field-probe.py --file <jsonl-path> --field <dot.path>` always exits 0 (diagnostic tool)
12. `--field` supports dotted paths (e.g., `utilization.times_active`); array indexing is NOT supported
13. Output JSON contains `field_present` (bool), `sample_value`, `records_sampled`, `record_index`, `probe_error` fields
14. Missing file reports `probe_error: "file not found: ..."` with `field_present: false` and exit 0
15. `_get_dotted` semantic: explicit null terminal returns `field_present: false` (same as absent segment) — aligned with `audit-schema-gate.py`

### BQ4. Q2 Gate Wire-Up (aspirations-verify)
16. `.claude/skills/aspirations-verify/SKILL.md` Q2 NEGATIVE CHECK block lists THREE gate classes: knowledge/capability (exhaustive-search-gate), infrastructure/operational (verify-before-assuming-gate), statistical/audit (zero-count-gate)
17. Q2 block invokes gates via `py core/scripts/...py`, NOT `bash core/scripts/...py` (bash would silently fail — gates are Python scripts)
18. Q2 block instructs: "ALL triggered gates must pass (exit 0). Overlap is intentional defense-in-depth, not a bug."
19. Q2 block maps a gate exit of 1 to Q2 FAIL → `all_passed = false`, status → pending, `verification_gap` appended to `sensory_buffer`

### BQ5. Classifier Semantic Override (aspirations-execute Phase 4-post)
20. `.claude/skills/aspirations-execute/SKILL.md` Phase 4-post has a block labeled `SEMANTIC OVERRIDE: knowledge-debt closure (rb-245 / anti-pattern 2)` after the `outcome_class = "routine"` assignment
21. The override checks `goal.closes_knowledge_debt` is non-empty AND (debt cleared OR tree node `last_updated == today`) — if so, forces `outcome_class = "deep"` with log line `▸ DEBT-CLOSURE OVERRIDE`
22. Safety comment added: `SAFETY: Goals that actually close knowledge-debt ALWAYS become "deep" (override above)`
23. Phase 4-post retains all prior SAFETY lines (non-recurring, failed, findings-present, bias-toward-deep)

### BQ6. Goal Schema + Auto-Detect Fallback
24. `core/config/conventions/goal-schemas.md` has a `# Knowledge-Debt Closure Field` section documenting `closes_knowledge_debt: ["<node-key>", ...]`
25. Schema docs say "A goal with this field set is NEVER routine-classified"
26. `.claude/skills/aspirations-state-update/SKILL.md` Step 8 deep-path has a `Knowledge-debt auto-detect fallback` block after `step_8_tree_encoded = true`
27. Auto-detect calls `wm-read.sh knowledge_debt --json`, matches the just-written `node.key` against any debt entry, and back-populates `goal.closes_knowledge_debt` via `aspirations-update-goal.sh` when matched
28. `.claude/skills/decompose/SKILL.md` Step 5 sub-goal assembly reads `wm-read.sh knowledge_debt` and pre-populates the field when sub-goal title/description/category references a debt `node_key`

### BQ7. Rule + Convention Updates
29. `.claude/rules/verify-before-assuming.md` has a Rule 5 "Statistical / audit negations require schema verification (rb-245)" referencing `zero-count-gate.py` and `jsonl-field-probe.py`
30. Anti-patterns list includes "98% of records have X=0 without probing whether X is the correct field name (rb-245 — the original audit retracted after probing showed the counter was at a different nested path)"
31. `core/config/conventions/negative-conclusions.md` has a new section `## Statistical / Audit Negations (rb-245)` with a Protocol subsection specifying probe-first then gate-pass
32. `core/config/conventions/negative-conclusions.md` "Enforcement Points" list has entry 5 for Phase 5 Q2 gate wire-up

### BQ8. Dashboard Surface (agent-completion-report)
33. `.claude/skills/agent-completion-report/SKILL.md` Phase 2 has step 3c (`Knowledge-debt closures in the report window`) collecting `closes_knowledge_debt` from completed goals
34. Phase 2 step 11e computes `knowledge_debt_oldest_age_days` and `knowledge_debt_entries` (top 5 by sessions_deferred/age)
35. Phase 3 has a `## Knowledge Debt` section between `## Knowledge` and `## Message Board`, listing outstanding debts + closure events, omitted when both counts are zero

### BQ9. Reasoning Bank + Guardrail Entries
36. Reasoning bank has `rb-247` (Windows bash subprocess → prefer direct python3), `rb-248` (grep core/scripts for sibling gates before forging), `rb-249` (regex `%\b` trap) — all dated 2026-04-18
37. Guardrails has `guard-152` "Before creating a new enforcement gate (any `core/scripts/*-gate.py` or `audit-*.py`), run an `ls`..."

### BQ10. Integration Smoke (rb-245 replay)
38. **Runtime**: Probing `times_triggered` (legacy field) against the live `guardrails.jsonl` returns `field_present: false`
39. **Runtime**: Probing `utilization.times_active` against the same file returns `field_present: true`
40. **Runtime**: Gate invoked with the legacy probe result + original retraction claim ("98% of guardrails have `times_triggered=0`") exits 1 and cites schema drift in `reason`
41. **Runtime**: Gate invoked with the correct probe result exits 0

### BQ11. Backfill Correctness
42. **Runtime**: `backfill-closes-knowledge-debt.py --agent bravo --also-agent alpha --include-archived --require-tree-node` exits 0 with `proposed_count: 0` when all current debt `node_keys` are placeholders (current state of bravo's handoff)
43. **Runtime**: Same script without `--require-tree-node` produces false-positive matches against goals whose descriptions contain common words like "multiple" — expected; the flag is the correct default for this data

### BQ12. Gate Invocation Correctness (added session-48, 2026-04-18 review)
44. **Runtime**: `py core/scripts/exhaustive-search-gate.py --claim-text "test" --tiers-used tree --queries-count 1` produces valid JSON on stdout and exits 0 (no-trigger no-op path). The analogous `bash core/scripts/exhaustive-search-gate.py ...` form fails with exit 2, empty stdout, ≥500 bytes stderr — regression canary for the `bash <file>.py` silent-failure bug (guard-156)
45. **Runtime**: `py core/scripts/jsonl-field-probe.py` and `py core/scripts/audit-schema-gate.py` AGREE on explicit-null terminals. For a record `{"utilization":{"times_active":null}}`: probe reports `field_present: false`; gate reports `would_block: true`. The opposite result from either script indicates a semantic regression between the two tools
46. **Static**: `grep -rn "times_triggered" .claude/skills/{reflect,respond,aspirations-spark,aspirations-evolve,reflect-maintain}/SKILL.md` returns zero matches — guardrail-context drift is fully cleared. (`core/config/conventions/reasoning-guardrails.md` names the field only to say that guardrails do not carry it; do NOT include it in this grep.)
47. **Static**: `reasoning-bank.py` `UTILIZATION_COUNTERS` has a comment-block above it citing rb-245 and warning against reintroducing a top-level `times_triggered`. `audit-schema-gate.py._get_dotted` has a `DO NOT CHANGE` comment on the `cur is None → False` semantic. Both are load-bearing; removing either comment recreates conditions for the rb-245 class of bug
48. **Static**: `core/config/meta.yaml` `backpressure.audit_only_fields` block exists and lists at minimum `reflection-strategy.yaml: [roi_history, reflection_quality_log]` and `step-attribution.yaml: [step_attribution]`. Without this skiplist, meta-backpressure rolls back append-only audit logs as if they were tunable parameters (rb-504, the wk-001 systematic_bias). Verified by g-115-204.
49. **Runtime**: `py core/scripts/meta-backpressure.py` with a monitor on `reflection-strategy.yaml::roi_history` and 5+ below-baseline checks emits `audit_only_skipped` for that monitor and zero `rollback_actions` against that field. The legacy rollback path remains live for tunable fields (e.g., a non-listed field like `class_balance.targets` still rolls back at the same threshold). Verified by g-115-204 end-to-end test.

## BR. Session-49 Assistant-Mode Code-Review Regressions (rb-266 / rb-267 / guard-165)

Catches regressions of the three anti-patterns fixed in session-49 assistant-mode review (2026-04-18). Source fixes: `productivity-stop-gate.sh` dead notify-user block, `iteration-close.sh` hardcoded-recurring-in-WM-append, `iteration-close.sh` shell-into-Python interpolation.

### BR1. Productivity Gate — Notification Channels (rb-266)

1. **Static**: `grep -n "notify-user\.sh\|notify_user" core/scripts/productivity-stop-gate.sh` returns at most ONE match — the single explanatory comment explaining why NOT to re-add the path. Zero code references.
2. **Static**: `grep -nE "^\s*notify_user\s*:" core/config/aspirations.yaml` returns zero matches. The `productivity_gate:` block has `min_iterations` and `stop_threshold` only, plus an explanatory comment stating why no `notify_user` key exists.
3. **Static**: No `core/scripts/notify-user.sh` file exists (`test -f core/scripts/notify-user.sh` exits 1). `/notify-user` lives at `.claude/skills/notify-user/SKILL.md` and is LLM-invoked only. Any script attempting to call a nonexistent `notify-user.sh` is a rb-266 regression.

### BR2. iteration-close Recurring Lookup (rb-267)

4. **Static**: `grep -n 'local recurring="false"' core/scripts/iteration-close.sh` matches ONLY the final `[[ -z "$recurring" ]] && recurring="false"` safety default. No hardcoded-default `local recurring="false"` with a "tracks it separately"-style comment.
5. **Static**: `grep -n "aspirations-read.sh" core/scripts/iteration-close.sh` shows the lookup in `do_state_update` returns a tab-separated `asp_id\trecurring` line, parsed by `${lookup%%$'\t'*}` + `${lookup##*$'\t'}`. If only asp_id is emitted, the fix has regressed.
6. **Runtime**: After ≥5 autonomous iterations where at least one recurring goal completes, `bash core/scripts/wm-read.sh goals_completed_this_session | grep -c '"recurring": true'` returns ≥1. Verified by g-115-69.

### BR3. No Shell-into-Python Source Interpolation (guard-165)

7. **Static**: `grep -nE "r'\\\$[A-Z_]+'" core/scripts/iteration-close.sh core/scripts/productivity-stop-gate.sh` returns zero matches. Raw-string shell-var interpolation is the specific variant that misled readers into thinking it was injection-safe.
8. **Static**: `grep -nE 'py -c "[^"]*\$\{?[A-Z_]+\}?[^"]*"' core/scripts/iteration-close.sh` returns zero matches. The canonical shape is `VAR=val py -c '...'` with env-var reads inside single-quoted Python.
9. **Static**: `iteration-close.sh` `_checkpoint_refresh` uses `CP=... PHASE_NAME=... UPDATED=... py -c '...'` form; `do_state_update` lookup uses `READ_SH=... SRC=... GID=... py -c '...'` form; `do_verify` diary append uses `GID=... SUM=... py -c '...'` form. Presence of all three is the structural signal the env-var pattern is actually followed.

### BR4. g-115-66 rb-260/rb-261 Binding (this session's goal edit)

10. **Static**: `g-115-66` in `agents/alpha/aspirations.jsonl` has `verification.outcomes` of length 3 with explicit `rb-260` and `rb-261` string references. `verification.checks` has exactly two `command_check` entries: one exit-code check for `world/tree-maintenance-log.jsonl` presence, one count check for a pending drain-rate follow-up goal.
11. **Static**: `g-115-66.verification.checks[0].condition` is `"exit 0"`, NOT `"output is present"`. The earlier form used `[ -s F ] && echo present || echo missing` and collapsed setup-failure into "missing" — replaced during session-49 review.
12. **Runtime**: `bash -c 'source core/scripts/_paths.sh && test -s "$WORLD_DIR/tree-maintenance-log.jsonl"'` is the exact command in `checks[0].command`. It will fail (exit 1) until g-115-66 is executed — that is the correct pre-execution state.

### BR5. Felt-Sense Check-In Wiring (session 2026-04-22 install)

The felt-sense-checkin skill is a three-part contract: cadence-check script + precheck hook + config block. Any part missing silently breaks the cadenced ritual.

13. **Static**: `test -x core/scripts/felt-sense-cadence-check.sh && test -f core/scripts/felt-sense-cadence-check.py` — both files present. The `.sh` wrapper `exec python3`s the `.py`, so both must exist.
14. **Static**: `grep -q "^## Phase 0.5f" .claude/skills/aspirations-precheck/SKILL.md` — the precheck hook is present. Without this line the cadence gate is never invoked from the loop.
15. **Static**: `grep -q "^felt_sense:" core/config/aspirations.yaml && grep -q "^  goal_cadence:" core/config/aspirations.yaml` — config block is present with its primary knob. A missing `felt_sense:` block makes the Python script read `{}` and silently fall back to defaults; worse, a missing `goal_cadence` would make the skill fire every iteration.
16. **Runtime**: `bash core/scripts/felt-sense-cadence-check.sh --print-current` prints a non-negative integer and exits 0. This proves the script is runnable on this machine AND the completed-goal counter works. If this fails, the skill is dead.
17. **Static**: `grep -q "DO NOT REMOVE" core/scripts/felt-sense-cadence-check.py` — the fail-open outer guard's protective comment survives. rb-463 documents why the bare-except is load-bearing: any crash in the cadence gate without fail-open would block the entire aspirations loop.
18. **Static**: `.claude/skills/felt-sense-checkin/SKILL.md` contains a `## Return Protocol` section and a Cadence Gate phase that branches on the presence of `--cadence` in args (explicit `IF args contains "--cadence"` + `ELSE` pseudocode, not an always-run gate). This catches the specific prose-pseudocode drift that guard-387 was written to prevent; the check guards against it being re-introduced in this skill specifically.

## BR6. Signal-Strengthening Ships A+B+C+D (rb-475 / rb-476 / rb-477 / guard-420 / guard-421 / guard-422)

The four 2026-04-23 ships wire existing orphaned infrastructure into consumers: boredom counters (A), insights.jsonl (B), user-push classifier (C), insight curation (D). Each has a specific anti-regression check.

### BR6A. Boredom Signal Surfaced on Prime + Precheck

19. **Static**: `grep -q "wm-read.sh loop_state" .claude/skills/prime/SKILL.md` AND `grep -q "routine_streak_global" .claude/skills/prime/SKILL.md` — Phase 2 step 9 reads the counter. Without both greps, /prime has no boredom surface.
20. **Static**: `grep -q "Phase 0-pre.0b" .claude/skills/aspirations-precheck/SKILL.md` AND `grep -q "boredom-surface.sh" .claude/skills/aspirations-precheck/SKILL.md` AND `grep -q "⚠ BOREDOM" core/scripts/boredom-surface.py` — the pre-selection observability phase is wired, and the script that computes its line carries the near-threshold warning (`routine_streak_global=4`). The line used to be computed in the skill's prose; `core/scripts/tests/test_boredom_surface.py` pins it.

### BR6B. Insights Surfaced on Prime, Drained by Felt-Sense

21. **Static**: `grep -q "insights-read.sh --count" .claude/skills/prime/SKILL.md` — /prime reads the debt signal.
22. **Static**: `grep -q "sort entries by \`timestamp\` desc" .claude/skills/prime/SKILL.md` AND `grep -q "sort entries by timestamp desc" .claude/skills/felt-sense-checkin/SKILL.md` — both consumers have the imperative sort (guard-421). Without it, surfaced entries would be in file/append order (oldest first).
23. **Static**: `grep -q "insights-read.sh --mark-processed" .claude/skills/felt-sense-checkin/SKILL.md` — Phase 1b drains the queue. If missing, the /prime surface never clears and curation-debt grows unbounded.
24. **Static**: `grep -q "Phase 1b: Insight Curation" .claude/skills/felt-sense-checkin/SKILL.md` — the curation phase header is present (regression canary for someone "simplifying" the skill back to 7 lanes).

### BR6C. Step 8.77 User-Push Classifier With created_at Guard

Step 8.77 now lives in `core/config/state-update-audit-digest.md`, and its decision lives in `core/scripts/user-push-classify.py` (ported 2026-11-29). Until then items 25-27 and 29 grepped `.claude/skills/aspirations-state-update/SKILL.md`, which no longer holds the step, so they failed on every box; item 28 passed only because its awk range was empty.

25. **Static**: `grep -q "Step 8.77: User-Notable Event Push Classifier" core/config/state-update-audit-digest.md` AND `grep -q "user-push-classify.sh" core/config/state-update-audit-digest.md` — the step exists and calls the classifier rather than re-deriving it in prose.
26. **Runtime**: `python3 -m pytest -q core/scripts/tests/test_user_push_classify.py` passes. It pins every skip condition, trigger and the rate cap, including the created_at None-guard on Trigger 2 (`test_missing_or_unparseable_created_at_skips_trigger_2`; guard-420, rb-475). Without the guard, an Unblock goal with no created_at crashes on `(now - None).days`.
27. **Static**: `grep -q "SINGLE SOURCE OF TRUTH for THIS AGENT'S per-hour push cadence" core/config/state-update-audit-digest.md` AND `grep -q "wm-read.sh notification_log" core/config/state-update-audit-digest.md` — the rate cap reads the existing /notify-user log, no parallel counter (rb-477).
28. **Static**: `awk '/^# ── Step 8\.77:/,/^# ── Step 8\.78:/' core/config/state-update-audit-digest.md | grep -c "Append to agents/<agent>/journal"` returns 0, AND the same awk range is non-empty (guard-422 — no orphaned narrative writes inside the rate-cap path; the iteration Output: line is the single surface for rate-cap suppression). Check the range is non-empty, because an empty range also returns 0.
29. **Static**: `grep -q "Notify the user about" core/config/state-update-audit-digest.md` — Step 8.77 dispatches via canonical prose form (forged-skill-resolution.md), not `Skill(notify-user)` direct.

## BR7. Cadence-Tick Sibling-Ritual Seed-Stagger (g-270-02 / rb-566)

The fresh-eyes cadence-tick rituals (review @ 25, felt-sense @ 75, program @ 100) share `fresh-eyes-cadence-check.py`. On a mature world (`current_goal_count >= max(cadences)`) where all three WM slots are null (fresh-init scenarios), they would all first-fire on the same iteration — three user-facing pings in one turn (asp-270 session 59 incident). The fix adds a per-ritual `first_fire_offset` config field plus a seed-stagger branch that writes a synthesized `last_count` and returns noop, allowing each ritual to first-fire at staggered offsets (+5/+15/+30 goals from seed). Verified by g-270-02. Source: rb-566.

30. **Static**: `grep -c "first_fire_offset:" core/config/aspirations.yaml` returns exactly 3 — one per cadence block (`fresh_eyes_review`, `felt_sense`, `fresh_eyes_program`). Without all three, only some rituals stagger and the simultaneous-fire collision returns.
31. **Static**: `grep -q "seeded_for_stagger" core/scripts/fresh-eyes-cadence-check.py` AND `grep -q "first_fire_offset" core/scripts/fresh-eyes-cadence-check.py` — the seed-stagger branch markers are present. Without these, the legacy g-001-190 cap fires immediately on null slots and the stagger does nothing.
32. **Static**: `grep -q "First-fire normalization (g-001-190)" core/scripts/fresh-eyes-cadence-check.py` — the legacy first-fire cap (`diff = min(diff, goal_cadence)` from g-001-190) is preserved as a fallback. The seed-stagger branch must precede this cap, not replace it, so backward-compat is guaranteed when `first_fire_offset` is missing or 0 in a cadence config block.

## BR8. Sentinel-Lifecycle Gate Symmetry (Phase 0-pre / 0-pre2 / 0-pre3)

The aspirations-precheck has three precheck sentinel gates that follow the same wm-read → if non-null → action → wm-set null pattern. Each gate requires (1) a bash writer, (2) a WM slot name, (3) a precheck consumer. Asymmetry — bash writer without consumer — produces silent backlog accumulation (g-115-280 → g-115-281 incident: `fresh_eyes_dispatch_pending` was being written by `iteration-close.sh do_state_update` for 6+ days with no consumer, producing a 33-file / 605-LOC review backlog before the gap was caught). Source: g-115-281 (Phase 0-pre3 fix), rb-428 (sentinel-lifecycle pattern).

33. **Static**: `grep -cE "^## Phase 0-pre[0-9]?:" .claude/skills/aspirations-precheck/SKILL.md` returns exactly 3 — one section per sentinel gate (force_tree_maintain, force_experience_archival, fresh_eyes_dispatch_pending). Adding a new sentinel gate without a Phase 0-preN consumer recreates the g-115-280 incident.
34. **Static**: For each sentinel slot, both writer (in the named bash) and consumer (in precheck SKILL.md) must reference the slot name. The writer-side syntax varies (`bash "$SCRIPT_DIR/wm-set.sh" <slot>` in iteration-close.sh, `subprocess.run([..., "set", "<slot>"])` in experience-staleness-check.sh) — slot-name presence in the file is the universal check:
    - `grep -q "force_tree_maintain" core/scripts/iteration-close.sh` AND `grep -q "force_tree_maintain" .claude/skills/aspirations-precheck/SKILL.md`
    - `grep -q "force_experience_archival" core/scripts/experience-staleness-check.sh` AND `grep -q "force_experience_archival" .claude/skills/aspirations-precheck/SKILL.md`
    - `grep -q "fresh_eyes_dispatch_pending" core/scripts/iteration-close.sh` AND `grep -q "fresh_eyes_dispatch_pending" .claude/skills/aspirations-precheck/SKILL.md`
35. **Static**: the SUM of these three greps over `.claude/skills/aspirations-precheck/SKILL.md` is at least 3 — each consumer clears its own sentinel after firing (one-shot pattern). Without the clear, the gate re-fires every iteration and the LLM gets stuck in a dispatch loop.

    ```sh
    F=.claude/skills/aspirations-precheck/SKILL.md
    S="force_tree_maintain|force_experience_archival|fresh_eyes_dispatch_pending"
    raw=$(grep -cE "echo 'null' \| Bash: wm-set\.sh ($S)" "$F")
    verified=$(grep -cE "echo 'null' \| Bash: verified-wm-set\.sh ($S)" "$F")
    guarded=$(grep -A3 'sentinel-clear-guarded\.sh' "$F" | grep -cE "^[[:space:]-]*--slot ($S)")
    echo $(( raw + verified + guarded ))   # must be >= 3
    ```

    The `guarded` term counts a clear routed through `core/scripts/sentinel-clear-guarded.sh`, which satisfies this check's intent *more* strongly than the raw form: it clears only after proving by read-back that the gated write landed, and issues the clear as its own invocation (guard-1870).

    The `verified` term (g-115-3698) counts a clear routed through `core/scripts/verified-wm-set.sh`, which hardens the OTHER half: the clear itself. `guarded` proves the gated WRITE landed; `verified` proves the CLEAR landed, by read-back plus one retry, failing loud instead of silently re-arming the gate. They are complementary, not alternatives — a slot may legitimately end up under either. It is a separate term rather than an alternation inside `raw` for the reason the next paragraph gives: `wm-set\.sh` does not match `verified-wm-set.sh` after `Bash: `, so folding them would need a looser anchor, and looser anchors are exactly what failed here twice before.

    The two now COMPOSE rather than sit side by side: `sentinel-clear-guarded.sh` delegates its own clear to `verified-wm-set.sh` (g-115-3698), so a `guarded` clear is also a verified one and the two terms never need to both fire for the same slot. Until that change the guarded helper — the one file whose entire purpose is refusing to trust an rc — issued its own clear as `wm-set.sh … >/dev/null 2>&1` and judged it by rc alone, so an rc=0 write that did not persist printed its success line while the sentinel stayed SET. That is why `verified-wm-set.sh` is the single writer of every clear and this script is deliberately NOT the single writer of every dispatch; the reasoning, including why forcing artifact-less gates through `--verify` would manufacture the proof it claims to check, is recorded in the `sentinel-clear-guarded.sh` header under "WHICH HELPER DO I USE?".

    **Why two greps and not one alternation.** g-115-4177 first widened this to a single pattern accepting a bare `--slot <name>` anywhere in the file. A fresh-eyes review of that fix probed it against a synthetic file containing three bare *prose* mentions and zero real clears: it scored 3 and PASSED. That is fail-OPEN, and fail-open is the dangerous direction here — the check exists to catch a *missing* clear, so a predicate satisfiable by documentation text passes while a consumer has none. Anchoring `--slot` inside a 3-line window after the script name closes it (verified: live file 3, prose-only file 0).

    Both mistakes are the same mistake seen from opposite sides, which is the durable lesson: the original predicate pinned an *implementation* and so reported a hardened consumer as missing; the first fix pinned a *token* and so reported prose as a clear. A predicate must name the OBLIGATION — here, "a clear is issued for this slot by a consumer" — and each term must be anchored to something only a real consumer produces. Keep ALL THREE terms in sync when a further consumer migrates.

    That instruction has now been exercised once, which is worth recording because the migration was silent in the failing direction. g-115-3698 routed the `force_tree_maintain` and `fresh_eyes_dispatch_pending` clears through `verified-wm-set.sh`. Measured immediately before that edit: `raw`=2 + `guarded`=1 = 3, i.e. the check was passing at EXACTLY its threshold. The rename alone would have dropped `raw` to 0 and the sum to 1 — a FAIL reported against a file whose consumers had just been hardened, which is the same "pinned an implementation, so a hardened consumer reads as missing" error the paragraph above describes. Nothing in the rename itself would have surfaced it; the check and the edit live in different files. If you migrate a clear, run this snippet before AND after.
36. **Static (g-115-1553 — consumption-aware canary)**: the `fresh_eyes_dispatch_pending` consumer MUST stamp `fresh_eyes_last_dispatch` on handling, and the canary MUST read it. Unlike the other tracked sentinels, this one is re-armed by its writer on EVERY substantive deep close, so a bare presence-count canary false-fires even when the consumer keeps up; the canary instead keys on the dispatch timestamp advancing. All three must reference the slot:
    - `grep -q "fresh_eyes_last_dispatch" .claude/skills/aspirations-precheck/SKILL.md` (consumer stamps before clear)
    - `grep -q "fresh_eyes_last_dispatch" core/scripts/stale-sentinel-canary.py` (canary reads the advancement signal)
    - `grep -q "CONSUMPTION_AWARE" core/scripts/stale-sentinel-canary.py` (canary uses advancement, not bare `_is_set`, for re-armed sentinels)

## BR9. Tree-Encoding-Drift Gate Tree-Encoded Signal Wiring (g-115-282)

The tree-encoding-drift-gate increments `goals_since_last_tree_update` every state-update. Without a "tree was actually encoded this iteration" signal, the counter over-fires on iterations whose deep encoding work landed in non-tree stores (rules / board / RB / guardrails / docs). The `--tree-updated` flag (already in `iteration-close.sh` and passed to `state-update-audit.sh`) is the concrete signal; g-115-282 wires it through to the drift gate so the counter short-circuits to 0 (without setting the sentinel) when the iteration genuinely did tree work. Source: g-115-282 (filed in felt-sense iter-141 Lane 4, executed iter-141 same iteration).

36. **Static**: `grep -q "GATE_ARGS" core/scripts/iteration-close.sh` AND `grep -q '\[\[ "$TREE_UPDATED" == "true" \]\] && GATE_ARGS+=(--tree-updated)' core/scripts/iteration-close.sh` — the conditional pass-through array exists at the gate call site. Without this wiring the flag never reaches the gate and over-fire returns.
37. **Static**: `grep -q '"--tree-updated" in sys.argv' core/scripts/tree-encoding-drift-gate.py` — the gate parses the flag in main(). Without parsing, the flag is silently dropped even if iteration-close passes it.
38. **Static**: `grep -q "short_circuited" core/scripts/tree-encoding-drift-gate.py` AND `grep -q "g-115-282" core/scripts/tree-encoding-drift-gate.py` — the short-circuit branch and traceability tag are present. The branch resets counter to 0 WITHOUT setting `slots["force_tree_encoding"]`; without that asymmetry the flag would behave identically to the threshold-cross path (which DOES set the sentinel).

## BR10. core/scripts Exec-Bit Regression Check (g-115-1901)

This repo was authored on Windows (git stores `*.sh` at mode 100644) but runs on a Linux box, where a 100644 `*.sh` is NOT executable and DIRECT-EXEC chains (`exec "$DIR/foo.sh"`, `./foo.sh`) fail with 'Permission denied'. The gap hid because scripts invoked as `bash foo.sh` are unaffected — it surfaced only when an `exec`-chain hit it (echo boot 2026-07-10: `agent-aspirations-add-goal.sh` line 7 exec'd `aspirations-add-goal.sh`). g-115-1901 chmod'd the full core/scripts `*.sh` population to 100755 (git core.filemode=true records the mode change, which commits + propagates fleet-wide) and added this check so a newly-added `*.sh` at 100644 is caught before it breaks a direct-exec chain. Scope: core/scripts only (git-tracked); world/scripts exec bits are machine-local (external store, no POSIX-perm S3 sync — re-applied per machine).

39. **Runtime**: `bash core/scripts/check-sh-exec-bits.sh` exits 0 — every core/scripts `*.sh` carries the exec bit (100755). Exit 1 lists any file missing it (a Windows-origin `*.sh` committed at 100644). The check script itself carries +x, obeying its own rule.

## BR11. Gate-Firings Spool Sync-Exclusion Contract (g-115-2405)

Under `STORAGE_BACKEND=own-cloud`, `_gate_log.log()` appends each firing to a machine-local spool (`meta/gate-firings.spool.jsonl`) instead of paying a whole-object S3 RMW per record (measured 3.8–10.1s/append at ~40MB store); `gate-firings-flush.py` (iteration-close maintenance tick) drains it in one batched locked RMW. The lane is safe ONLY because the spool artifacts never sync: they are per-box buffers, and `owncloud_sync` pushing one box's spool to the shared S3 meta prefix would clobber peers' spools (the franken-copy class the spool exists to avoid). The flush lock (`gate-firings.spool.flush.lock`) rides the pre-existing `*.lock` glob. Removing any exclusion entry silently re-arms cross-box clobber. Source: g-115-2405 (spool lane), rb-3732 (spool+flush pattern).

40. **Static**: `grep -c "gate-firings.spool" core/scripts/owncloud_sync.py` returns ≥3 — the three exact-name exclusions (`gate-firings.spool.jsonl`, `gate-firings.spool.flushing.jsonl`, `gate-firings.spool.last-flush`) are present in `_EXCLUDE_NAMES`. AND `grep -q '"\*.lock"' core/scripts/owncloud_sync.py` — the glob covering the flush lock survives.
41. **Static**: `grep -q "_SPOOL_NAME" core/scripts/_gate_log.py` AND `grep -q "gate-firings.spool.jsonl" core/scripts/gate-firings-flush.py` — writer and flusher agree on the spool basename. A rename on one side only strands records in a file the other side never reads.
42. **Static**: `grep -q "gate-firings-flush" core/scripts/iteration-close.sh && grep -q "gate-firings-flush" .claude/skills/worker-loop/SKILL.md` — the flush tick must be REACHABLE FROM BOTH orchestrators: the reducer's do_productivity_check *and* the worker loop (Phase -0.15). Until g-306-432 this item asserted only that the flusher APPEARS IN `iteration-close.sh` — which was true, stayed true, and passed on every box while the lane was dead on every WORKER box: productivity-check is a reducer-only phase the worker loop skips by design, so worker gate firings spooled machine-locally and never reached the shared store (measured 522 records / 188,562 B stranded ~17h on box A; 194 / 68,556 B on box B). **guard-3448 — a gate is only as broad as its ENTRY POINTS; assert reachability, never mere presence.** Match on `gate-firings-flush` without an extension so both call shapes count (the reducer invokes the `.py`, the worker loop the `.sh` wrapper guard-350 requires of SKILL.md pseudocode). Without a reachable consumer, spooled firings accumulate unbounded and never reach the shared store (the g-115-280 writer-without-consumer class, applied to telemetry).

## BR12. Daemon History-Snapshot Delegation Contract (g-115-2407 / g-115-2410)

`mind_api/src/history.py::snapshot()` MUST delegate to `_fileops.save_history`
(the CAS-delta store) — it must NOT carry its own copy body. The pre-fix drift
(a private `shutil.copy2` body claiming byte-parity) went undetected from the
2026-05-22 CAS cutover until 2026-07-16, writing uncompressed, uncapped,
blacklist-free legacy copies (13.9G/4days on one box; filled another box's root
fs). Suite-level pin: `mind_api/tests/test_daemon_history_cas.py` (5 delegation
tests). These static checks catch the re-inline drift without needing pytest.
Source: g-115-2407 (echo) / g-115-2410 (alpha, fix-of-record).

43. **Static**: `py -3 -c "import ast; tree=ast.parse(open('mind_api/src/history.py').read()); calls=[n for n in ast.walk(tree) if isinstance(n, ast.Attribute) and n.attr in ('copy2','copyfile')]; imports=[n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module=='_fileops']; assert not calls, 're-inlined copy body'; assert imports, 'missing _fileops delegation import'; print('PASS')"` — the daemon writer delegates (imports from `_fileops`) and carries no private copy path IN CODE. AST-based, not substring: the module docstring's HISTORY narrative legitimately mentions `shutil.copy2` when describing the pre-fix drift, so a whole-file substring grep false-positives (caught at authoring time, 2026-07-16).
44. **Runtime**: `STORAGE_BACKEND=local python3 -m pytest mind_api/tests/test_daemon_history_cas.py` exits 0 — the delegation contract (CAS manifest + blob, dedup, restore-by-name, guard-600 corrupt-refusal, missing-source no-op) holds end-to-end.

## BR13. Changelog Machine-Local Sync Exclusion (g-115-2385)

`world/changelog.jsonl` is a per-machine append log: every box's `_fileops` locked
write appends to its OWN copy, and the multi-machine per-machine-suffix +
aggregation design is deferred (lodestar-bug-master-list B15). The
`owncloud_sync._EXCLUDE_NAMES` entry is what keeps the per-box copies from
last-writer-wins clobbering each other through the shared S3 key — and the
backend's `_machine_local()` consults the same policy, so the exclusion also
short-circuits `_refresh` before any S3 contact (lane W2-iii of the g-115-2385
read-lane enumeration). A ~33MB pre-exclusion relic object exists at the S3 key;
it is dead (never pulled, never updated) and is NOT evidence the file syncs.
Removing the exclusion entry silently re-arms cross-box changelog clobber.

45. **Static**: `grep -q '"changelog.jsonl"' core/scripts/owncloud_sync.py` — the exact-basename exclusion survives in `_EXCLUDE_NAMES`. Verified by g-115-2385.

## BR14. aspirations-query Six-Key Projection — Guards Reading Beyond It Need `--full` (g-115-3127)

`aspirations-query.sh` returns exactly SIX keys by default — `asp_id`, `category`,
`goal_id`, `source`, `status`, `title`. Every other field (`claimed_by`,
`defer_reason`, `blocked_by`, `blocker_ref`, `id`, `participants`) is absent unless
`--full` is passed, which widens the projection to 88 distinct keys. A guard that
tests an absent field reads null on EVERY record and inverts silently:

- felt-sense Phase 2's Multi-Agent Safety Rule — added *after* the g-115-683
  partner-race incident — concluded "claimed_by is null → safe to mutate" for
  partner-claimed goals, i.e. the guard was inert against the exact race it was
  written to prevent.
- felt-sense Phase 3 classified every blocked goal as having no recorded block
  reason, silently contradicting the authoritative `reason-less-blocked-check.sh`.
- `aspirations-graceful-stop`'s orphan-revert referenced `goal.id` while the
  projection returns `goal_id`, so the revert could pass an empty goal-id to a
  status mutation.

Measured 2026-07-25: `claimed_by` present on 0/190 records without `--full`, 8/190
with it. Dedup probes that only test result-COUNT through a server-side
`--goal-field` filter correctly do NOT need `--full` (the filter runs before the
projection). This is the rb-245 discipline applied to a query projection: verify the
field is in the schema before believing it is null.

46. **Static**: `grep -q 'Bash: aspirations-query.sh --goal-status in-progress --full' .claude/skills/felt-sense-checkin/SKILL.md && grep -q 'Bash: aspirations-query.sh --goal-status blocked --full' .claude/skills/felt-sense-checkin/SKILL.md` — felt-sense Phases 2 and 3 keep `--full`, so the `claimed_by` and `defer_reason`/`blocker_ref` guards stay live. Anchored on the `Bash:` code line, not surrounding prose (guard-1099). Verified by g-115-3127.
47. **Static**: `grep -q 'Bash: aspirations-query.sh --goal-status in-progress --full' .claude/skills/aspirations-graceful-stop/SKILL.md` — the orphan-revert loop keeps `--full`, so `goal.id` resolves instead of mutating with an empty id. Verified by g-115-3127.
48. **Static**: `awk '/= "--triage" \]; then exit/{t=NR} /run-invisible-suites\.sh/{i=NR} END{exit !(t && i && t<i)}' core/scripts/run-full-suite.sh` — `run-full-suite.sh`'s `--triage` short-circuit must stay ABOVE the invisible-suite and domain halves. `--triage` RUNS NOTHING: it re-reads chunk logs a prior run already wrote. If a future suite-half is appended and the short-circuit is left below it (or moved), `--triage` silently starts executing full suites it never examined, and folds their exit codes into a verdict that is about the framework chunk logs alone — including misreading triage's rc=1 ("genuine unowned reds found", its actionable result) as "the framework half did not pass". Order-aware by construction, so a check that greps only for the line's presence cannot catch the reordering. Discriminator confirmed 2026-07-31: passes on the current tree, and the same awk with the two patterns swapped exits 1. Verified by g-115-4321.
49. **Static**: `grep -qE '^_DEFERRED_RESOLVE_RC=\$\?' core/scripts/run-full-suite.sh && ! grep -qE '^DEFERRED_PATHS=.*2>/dev/null' core/scripts/run-full-suite.sh` — the deferred-testpath resolver in `run-full-suite.sh` must capture its exit code and must NOT silently discard the resolver's stderr. Both halves matter and they fail differently: without the rc capture a crashed resolver yields an empty `DEFERRED_PATHS`, so the runner prints NOTHING about deferred paths and a reader cannot distinguish "no deferred paths configured" from "the resolver died" — silence reads as coverage. Without the stderr, the failure is unattributable even once noticed. This is the `verify-before-assuming.md` rule-4 class (a `2>/dev/null` command is ZERO signals, not one) applied to the very tool whose job is to report what did NOT run: `run-full-suite.sh` already reports only what it ran and never what it declined to look for (guard-1760), so a silent resolver failure regenerates exactly the 1,448-test blind spot g-115-3748 closed. Anchored at line-start on the executable assignment, not on prose or comments (guard-1099) — the file now contains comments quoting the old silent form, and an unanchored grep would match those and pass forever. Mutation-proven 2026-07-31: commenting out the rc-capture line turns the check red. Verified by g-115-3748.

## BR15. A Wrapper Flag Implemented in Python and Missing from the Shell Case Block Is Unreachable — and Its Own Named Test Can Still Pass (g-115-4777 window)

`core/scripts/_team_belief.py` implemented `--domain` (g-306-29) end-to-end: argparse
registration, threading into `supersede_beliefs`, storage on the record. Its test file
carried `test_domain_field_recorded_when_provided`, which passed. `core/scripts/team-belief-write.sh`
— the ONLY invocation path documented anywhere, and the one fresh-eyes-review Phase 2.6c
instructs callers to use — had **zero occurrences of the string `domain`**. Its arg loop's
catch-all `*) shift;;` silently discarded the flag and its value, so `PY_ARGS` never carried it.

Every partner belief written through the documented path therefore stored `domain: null`, and
`aspirations-precheck` Phase 0-pre.0a's contradiction detector — which by design evaluates ONLY
beliefs carrying a checkable `domain` — ran against a structurally EMPTY candidate set. Its
`clean (no domain-belief contradictions)` verdict was vacuous, not negative: it reported on zero
beliefs, not on zero contradictions. Measured fleet-wide at 100%, which is the tell — a
writer-discipline problem does not come out at 100%.

Three things conspired, and each is worth carrying separately:

- **The test tested the layer that was never broken.** `test_domain_field_recorded_when_provided`
  calls `supersede_beliefs(domain=...)` — the Python function — while the production shape is
  `bash team-belief-write.sh --domain ...`. guard-920's class exactly: a regression test must
  replicate the literal production arg shape, not the contract-ideal one. A reader checking
  "is `--domain` covered?" finds a green test with the right name.
- **The detector-of-detectors was blind to the line the flag was written on.**
  `skillmd-flag-audit.py` exists to catch a SKILL.md call site using a flag its wrapper does not
  accept. It reads only the FIRST line of a `Bash:` call site and does not follow backslash
  continuations; Phase 2.6c's call is four lines with `--domain` on the last. Controlled probe:
  three fixtures, `scanned_lines=3`, plain and bracketed continuations both invisible AND both
  counted as resolved with zero skips. Blast radius 70 of 2,469 call sites. Recorded as FIX 6 on
  g-115-3122.
- **Two existing entries already said not to do this.** guard-2172 (a wrapper's accepted flags
  live in its argument-parsing case block ONLY) and rb-538 (multi-layer arg parsers silently drop
  unknown flags). The flag was passed on the SKILL.md's authority without consulting either.

The check below is deliberately BOTH halves, because they fail differently: a case arm without the
`PY_ARGS` forward parses the flag and then discards it (indistinguishable from today's bug at the
storage layer), and a forward without the case arm can never fire. Anchored on the executable
lines, not on the surrounding comment — this file's own comment quotes the broken state, and an
unanchored grep would match the comment and pass forever (guard-1099).

50. **Static**: `grep -qE '^\s+--domain\)\s+DOMAIN=' core/scripts/team-belief-write.sh && grep -qE '^\[ -n "\$DOMAIN" \] && PY_ARGS\+=\(--domain ' core/scripts/team-belief-write.sh` — `team-belief-write.sh` must both PARSE `--domain` into `DOMAIN` and FORWARD it into `PY_ARGS`. Either half alone silently restores the vacuous-detector state described above. Mutation-proven 2026-08-03: deleting the case arm turns the check red; deleting the forward turns it red independently. Verified by g-115-4777 window (alpha).
51. **Runtime**: `bash core/scripts/team-belief-write.sh --about <partner> --belief "<text>" --domain "<focus>"` then read `agent_status.<self>.beliefs` — the newest entry's `domain` must be the passed string, NOT null. This is the live-behavior twin of check 50 and catches the whole class rather than one wrapper's syntax: a drop introduced at the wrapper, in `_team_belief.py`, or at the daemon write all present identically as a null field. Pair it with the negative control (same call WITHOUT `--domain` must still exit 0 and store null) — without the pair, a wrapper that hard-codes a non-null domain would pass. Verified by g-115-4777 window.

The check below guards a gate that was UNREACHABLE BY CONSTRUCTION rather than merely wrong — the
worst shape to leave uncovered, because an unreachable gate and a gate that finds nothing produce
identical output forever. `aspirations-all-blocked` B6.7 Target 1 grouped blocked goals by the FULL
`blocker_ref.external_id`, which is near-unique per goal, then gated aspiration synthesis on
`affected_count >= 2`. The PRIMARY synthesis target — added first, explicitly to honor a user
directive about creating more aspirations — could therefore never fire. Filed by omni from
ZDS-Mind (76 ids / 76 distinct / max-sharing 1); reproduced here on a live 169-goal blocked queue
(159 distinct of 169, max-sharing 3 — so a rare group CAN reach 2, making the defect intermittent
rather than total, which is exactly why it survived). Fixed to group by the external_id CLASS
PREFIX (text before the first colon), which yields 6 patterns at >= 2.

BOTH halves are required and they fail differently. Without the positive half a revert to any other
key passes silently; without the negative half the old line could be restored alongside the new one
and the positive grep would still match. The negative half filters comment lines FIRST because the
SKILL.md deliberately documents the defect in prose ("DO NOT group by the FULL external_id") — an
unfiltered grep would match that documentation and report the bug present forever (guard-1099, the
same anchoring trap check 50 describes).

52. **Static**: `grep -qE '^[[:space:]]+Iterate parsed\.blocked_goals\. Group by the external_id CLASS PREFIX' .claude/skills/aspirations-all-blocked/SKILL.md && ! grep -vE '^[[:space:]]*#' .claude/skills/aspirations-all-blocked/SKILL.md | grep -qE 'Group by blocker_ref\.external_id'` — B6.7 Target 1 must group by the external_id CLASS PREFIX and must NOT carry the full-external_id form on any non-comment line. Both halves run and verified green 2026-08-04 (bravo, uname -r 6.8.0-136-generic); the positive pattern occurs exactly once in the file, on the executable line. MUTATION-PROVEN the same day against a temp copy, three cases: rewriting the key to `blocker_ref.type` turns it red; appending the old full-external_id form on an executable line turns it red independently; appending that same form inside a `#` comment leaves it GREEN — the third case is the one worth running, because it proves the comment filter works rather than asserting it, and this file's own prose documents the defect it must not match. Verified by g-115-4923.

53. **Static**: `grep -qE '^[[:space:]]*Bash: bash core/scripts/fresh-eyes-series-n\.sh( --prior( --rules)?)?$' .claude/skills/fresh-eyes-review/SKILL.md && grep -qE 'sort -n \| tail -1' core/scripts/fresh-eyes-series-n.sh && grep -qE 'directive-lane-series-' core/scripts/fresh-eyes-series-n.sh && ! grep -vE '^[[:space:]]*#' .claude/skills/fresh-eyes-review/SKILL.md | grep -qE "sed -n '1,140p'|match\(" && ! grep -qE '\$[0-9]|\$@|\$\*' .claude/skills/fresh-eyes-review/SKILL.md` — fresh-eyes-review Phase 2.0(a) must CALL the series-index probe script (`core/scripts/fresh-eyes-series-n.sh`, bare or with `--prior`, which adds the prior point from the same read: LLM-reduction item 395, or `--prior --rules`, which also prints the Decision Rules' headers and rule starts: item 494), the script must derive N as the MAX over the shard's own indices (order-independent), and the SKILL.md must NOT carry the old positional top-entry read or an inline awk `match(` on any non-comment line, nor ANY positional parameter (`$0`-`$9`, `$@`, `$*`) anywhere, because a skill body is rewritten with the invocation arguments before it is read (g-115-10980, guard-5508).

**Updated 2026-10-03 (g-115-10980).** The probe moved out of the SKILL.md into `core/scripts/fresh-eyes-series-n.sh`, because the harness rewrites a positional parameter in a skill body with the invocation arguments: under `--cadence` the inline awk read `match(--cadence, ...)`, which is valid awk, exits 0 and prints nothing, so the table-row branch vanished and a table-only shard read 34 against a true 202. The paragraphs below were measured on the INLINE form and are kept as history; the contract they defend (an order-independent MAX, never a positional top-entry read) is unchanged. The check now pins the call, the script's MAX pipeline and shard path, the absence of an inline `match(` or the old head read on any executable line, and the absence of ANY positional parameter in the file (comments included, since injection does not read comments). MUTATION-PROVEN the same day against temp copies, each `&&` conjunct also run alone to attribute the failure: the live files are GREEN on all five; deleting the call fails conjunct 1 only; `sort -n | tail -1` turned into `head -1` fails conjunct 2 only; a positional token inside a `#` comment fails conjunct 5 only; an inline `match(` on an executable line and the old `sed -n '1,140p'` read both fail conjunct 4 only; removing the shard path from the script fails conjunct 3 only; and `match(` appended inside a `#` comment leaves the check GREEN, which is the case worth running because it proves the comment filter works rather than asserting it. The first run of this proof returned rc=127 on every case, including the GREEN control, from a relative path the harness no longer resolved after `cd` — the control is what exposed it.

**Why ORDER-INDEPENDENCE is the contract.** The five `directive-lane-series-<agent>.md` shards have diverged into THREE layouts (measured 2026-08-12, bravo, uname -r 6.8.0-137-generic, all five shards read): alpha is newest-FIRST (N=66 at line 129, archived rows at 1031); bravo (N=18..41) and foxtrot (N=38..42) are oldest-first with the newest point at the TAIL; echo/zeta are index/rollup splits in a third shape. So ANY positional read is correct for exactly one layout and silently wrong for the others, returning a real-looking series either way. Both the old head-read AND the bravo-specific "read the TAIL" correction recorded at N=40 are the same mistake — one agent generalizing its own shard. This is the instrument behind the whole PM-First rule-1a series, so a wrong N mislabels a durable node; the prior instruction had already produced two mis-numbered briefings (N=57 and N=65, both drafted with the cadence diff instead of the index).

BOTH halves are required and they fail differently. MUTATION-PROVEN 2026-08-12 against temp copies, four cases: the live file is GREEN with the positive pattern occurring exactly once, on the executable line; reverting that line to `sed -n '1,140p'` turns BOTH halves red; re-adding the old form on an executable line ALONGSIDE the new one turns only the NEGATIVE half red, so without it a re-introduction passes silently; and appending the old form inside a `#` comment leaves it GREEN. That fourth case is the one worth running — this SKILL.md deliberately quotes the defect in prose in order to retract it, so an unfiltered negative grep would count the correction as the bug and report it present forever (guard-1099, the same anchoring trap checks 50 and 52 describe).

Scope caveat, carried from the SKILL.md rather than asserted here: the max-heading probe is verified against ground truth for alpha=66, bravo=41, foxtrot=42, and is NOT verified for echo (returns 15) or zeta (returns 34 while an N=58 token exists elsewhere in that file). This check enforces that the order-independent FORM is what is on disk; it does not assert the probe is correct for all five shards. Verified by g-001-343 window (felt-sense Phase 5a).

54. **Static**: `awk '/^    IF claimed_by is null AND claimed_by_sid is not null/{g=NR} /^    IF \(claimed_by is null\) OR \(claimed_by ==/{a=NR} END{exit !(g>0 && a>0 && g<a)}' .claude/skills/felt-sense-checkin/SKILL.md && grep -qE '^Output: "  fields: claimed_by \{n_name\}' .claude/skills/felt-sense-checkin/SKILL.md` — felt-sense Phase 2's Multi-Agent Safety Rule must carry the name-less-sid skip branch, that branch must appear BEFORE the mutation-authorizing IF, and the mandated output must carry the field-presence census beside the four-reason tally.

**Why ORDERING is the contract, not mere presence.** The authorizing line is `IF (claimed_by is null) OR (...)`. That bare disjunct is CORRECT once a preceding branch has already skipped foreign-sid rows — and catastrophic if the branch sits after it, because the loop reaches the authorization first and mutates. So a presence-only grep passes on a file where the guard is dead code. This is why the check is an `awk` line-number comparison rather than the two greps it would otherwise be.

**Why the census half is a SEPARATE contract.** The four-reason tally reports the predicate's VERDICT; the census reports its COVERAGE. Following the rule correctly yields an identical clean tally whether or not the predicate spans its population, so the tally cannot detect a hole in itself — the sweep had run many times without surfacing this one. What surfaced it was printing `claimed_by 9/1980` beside `claimed_by_sid 11/1980` and seeing they do not reconcile (2 rows carried a live sid with no name: g-326-281 sid 0a35f258 executed_by bravo, g-335-1264 sid 2d2bbb96 executed_by foxtrot — both with `executed_by_sid == claimed_by_sid`, so the surviving field still named its holder exactly). Losing the census re-blinds the coverage half while leaving the verdict half green, which is why it is ANDed here rather than trusted to the prose.

MUTATION-PROVEN 2026-08-19 (echo, uname -r 6.8.0-137-generic, own-cloud), three cases against temp copies, plus a positive control that both anchors matched on the live file (guard@399 < auth@405): the live file is GREEN on both halves; deleting the guard branch turns the ordering half red; MOVING that branch to sit after the authorizing IF — the dead-code case a presence grep cannot see — turns it red independently; and deleting the census line turns the second half red while the ordering half stays green, so the two halves fail separately as intended. Note the first attempt at this check returned a plausible rc=1 on the LIVE file from an `eval`-level awk syntax error, not a real red (`backslash not last character on line`) — the stderr was the only tell, and a `2>/dev/null` would have recorded a false regression. Keep the anchors `$`-free and never wrap this check in `eval` (guard-2298). Guardrail: guard-4434. Verified by the g-115-5766 felt-sense window (Phase 5a).

55. **Runtime**: `py -3 core/scripts/worker-artifact-rate.py` — of the NON-ROUTINE goals a worker Body completed, at least 60% must have produced >=1 learning artifact (a reasoning-bank entry or a guardrail attributed to that goal id). This is the standing detector behind g-306-204's soak gate. The worker path skips every reducer-only encode phase, so worker learning reaches a store ONLY through the four capture lanes and the reducer's replay of them; if that bridge stops working, worker goals keep closing and nothing is encoded — and the failure is invisible, because a store receiving nothing looks exactly like a store with nothing to receive (rb-8477).

**`INSUFFICIENT DATA` is a PASS-equivalent state, not a failure, and reading it as either a pass or a fail is the mistake this paragraph exists to prevent.** The population key is `completed_by_role`, a GOING-FORWARD stamp added by g-306-204 (writer: `iteration-close.sh` do_verify; allowlist: `core/scripts/_goal_fields.py`). It was necessarily 0 on the day it shipped and fills per-box as each daemon restarts — the daemon imports its field allowlist at process start, so until a box cycles, its stamp write is refused and the field simply stays absent (handled non-fatally by the writer's `|| agent-name`). A rate over N=0 is not 0% and not 100%; it is unmeasured. Below `--min-sample` (default 10) the script therefore reports INSUFFICIENT DATA and exits 0 without claiming a verdict, which is the correct behaviour rather than a gap to be "fixed" by lowering the sample floor (guard-4093: a zero with a blind lane is UNREACHABLE, not EMPTY).

**ABSENT IS NOT "reducer".** `bash-agent-inject.py` exports `BODY_ROLE` only on the worker fork path, so the reducer never sets it and an unset value means reducer-OR-unknown. The script's comparison group is labelled `unstamped (reducer-OR-unknown)` for exactly this reason and MUST NOT be quoted as the reducer rate — the soak gate's "zero regression in reducer artifact rate" is NOT measurable from this field alone. The rate is also a FLOOR, not the full artifact set: tree nodes and experience files are not indexed by goal id in a form this can join on, so a goal that produced only a tree node reads here as producing nothing. Under-counting is the safe direction for a detector (it cannot manufacture a passing rate), but never quote the number without that caveat.

**The script refuses rather than reports when its join breaks (rc=2).** Every figure it emits is an INTERSECTION of two id sets, and an intersection's failure mode is a clean zero that reads as a measurement. This is not hypothetical: the script's own first run reported 0 of 636 because it read `goal_id` — the key `aspirations-query.sh`'s default projection emits — against the raw store, which keys goals on `id` (guard-4024). It now accepts both names AND refuses with rc=2 when goals were scanned and artifacts indexed but nothing matched at all. MEASURED at introduction (2026-08-22, agent-name worker Body, uname -r 6.8.0-137-generic, own-cloud): artifact index 3,195 ids over 660 completed goals; worker-stamped non-routine population 0 (INSUFFICIENT DATA, as expected); unstamped non-routine 636 with 270 carrying an artifact = **42.5%**. Note that baseline sits well BELOW the 60% bar the soak gate sets, so the target is an improvement goal and not a description of current behaviour. Tests: `core/scripts/tests/test_worker_artifact_rate.py` (10, covering both id shapes, the min-sample state, both sides of the threshold, the broken-join refusal, and the window guard below); the id-fallback, the refusal and the window guard are each mutation-proven at `sabotage_sites=1`. Verified by g-306-204.

**POPULATION SIZE AND POPULATION SPAN ARE INDEPENDENT, and `--min-sample` bounds only the first.** The soak gate this check serves is explicitly a TWO-WEEK full-fleet window, so a rate computed over a four-day-old population is not the gate's measurement however large that population is. MEASURED 2026-09-05 (agent-name worker Body, uname -r 6.8.0-138-generic, own-cloud, g-306-204 unit `artifact-rate-attribution-audit`): the stamped population went **0 on 2026-08-22 → 228 on 2026-09-05**, with the FIRST worker-stamped close on **2026-09-01** — a four-day span, so `--min-sample 10` was satisfied within HOURS of the first worker close and the check flipped straight from INSUFFICIENT DATA to `FAIL: 10/228 (4.4%)`. That FAIL is the same vacuous verdict the paragraph above refuses on the size axis, arriving on the span axis instead (rb-8767: an analyzer blind to its own eligible population emits a confident extreme, not a None; guard-2854: a window too small to have shown the effect is not evidence about the effect). `--min-window-days` (default 14, `0` disables) now withholds the verdict as `INSUFFICIENT DATA (window)` while still printing the current rate labelled **trend only** — withholding a verdict must not also withhold the number a reader is watching. An UNREADABLE span withholds too rather than passing: "not measured yet" is true, while a pass would assert the bridge is healthy on evidence that cannot support it. `--json` carries `insufficient_reason` (`population` | `window` | null) and population shortfall outranks window shortfall, because more elapsed time never fixes a population of one. Do NOT read the 4.4% as the bridge's artifact rate: it is a floor (see ABSENT IS NOT "reducer" above) over a four-day cohort whose relay path runs at the reducer's replay cadence — of 296 relay-marked store entries, only 19 join a worker-stamped goal at all and 240 name a goal id absent from `aspirations.jsonl` entirely (they sit in `aspirations-archive.jsonl`, which this script does not read; archiving does NOT skew the worker rate, because a goal absent from the denominator is absent from the numerator too).

56. **Runtime**: against `.claude/skills/drain-temp/SKILL.md`, `grep -c 'temp-decisions.sh pending'`, `grep -c 'temp-decisions.sh decide'` and `grep -c 'temp-decisions.sh show'` must each return at least 1, and `grep -cE '^[[:space:]]*python3 "\$script_dir/temp_decisions\.py" --temp-dir "\$temp_dir" deletable' core/scripts/temp-drain-purge.sh` must return 1 — the temp review records one decision per item, and the purge deletes only what that decision log lists. The purge anchor matches the INVOCATION, not the name, so commenting the call out fails the check (negative control: a `# `-prefixed copy of the line returns 0). WHAT THIS CHECK REPLACED (2026-10-05): it used to pin three anchors of `/drain-temp` Phase 2.5 — `guard-4864`, `THE DEFAULT IS NOT TO STAMP`, `is FALSE for exactly the third-class suffixes` — the `.drain-watermark` stamp that licensed Lane 1 to delete every "third-class" file older than it. That step's census globbed only `*.md` and `*.json`, so the stamp condemned exactly the files no pass had looked at: MEASURED 2026-08-22 (alpha, uname -r 6.8.0-137-generic, g-001-360) `would_purge` **0 -> 31**, every one a recovery layer. The watermark is retired with Phase 2.5: a deletion now needs a recorded per-item `discard` whose content fingerprint still matches what the reviewer saw, so no batch license is left to over-advance. The lesson that survives is the one that incident taught — a deletion license must name the items it covers — and an anchor reading 0 here means the skill or the purge has drifted back toward deleting by type or by age. Verified 2026-10-05 (bravo, hostname desktop-host, uname -r 3.4.10-87d57229.x86_64): the three skill anchors return 4, 1 and 1, the purge anchor 1, the negative control 0. (⚠ Each anchor is deliberately SHORT and verified to sit within ONE line. The first draft of this check grepped the full sentence `ONLY WHEN THE DRY-RUN PROVES IT LICENSES NOTHING YOU DID NOT CLASSIFY`, which spans a line wrap between `THE` and `DRY-RUN` — so it returned 0 against a file where the contract was fully present and committed, i.e. a check that reports REVERTED forever regardless of the truth. Caught within a minute only by running the check against its own target immediately after writing it; the failure mode is a permanent false alarm, which is the direction that trains readers to ignore the checklist. When authoring any grep-based check here, `grep -c` the pattern before committing it, and prefer a short single-token anchor over a quotable sentence — prose in this repo is hard-wrapped.) The original check and its incident: guard-4864, commit `97840c3ad`, g-001-360; the replacement: `core/config/conventions/temp-store.md` § The decision log.

57. **Static**: `grep -cE '^[[:space:]]*bash "\$SCRIPT_DIR/shipped-claim-store-check\.sh"' core/scripts/iteration-close.sh` must return 1 — the shipped-claim detector must keep a LIVE, UNCOMMENTED call site inside `do_state_update()`. The detector compares a completed goal's CLAIMED store-backed artifact symbols against what the STORE actually holds, and it is report-only, so a wiring regression produces no error anywhere: the gate simply stops running and every future close reads clean. That is the rb-7741 producer-shipped-consumer-absent class, and the goal that shipped this detector (g-115-7299) named it explicitly in its own verification — "a sweep with no caller is indistinguishable from a sweep that always returns clean".

**Why the `^[[:space:]]*bash` anchor rather than a bare name grep.** A bare `grep -c 'shipped-claim-store-check'` cannot tell an invocation from a mention, so commenting the call out would leave the check green — the exact distinction the goal's own not_machine_checkable check required a human reviewer for. ANCHOR VERIFIED BEFORE COMMITTING, per the lesson in check 56: live file returns **1**; a temp file containing the same line prefixed with `# ` returns **0**; and the file carries exactly ONE mention of the script, which is that invocation, so deletion and comment-out both fail the check identically. Both failure directions are regressions, so collapsing them is correct here. Verified by the g-115-7299 felt-sense window (Phase 5a), zeta, uname -r 6.8.0-137-generic.

## BR16. Time-Bomb Tests — an Absolute Timestamp Compared Against now() (g-115-6731)

Three measured instances, three one-off fixes, zero mechanical coverage until now:
g-326-408 (`test_digest_cost_slot` hardcoded a wall-clock date, RED every day after
2026-08-17); g-115-5539 (mind_api conftest experience fixtures crossed the 90-day
staleness boundary); 2026-08-19 (`test_goal_claim_commit_gate.py` pinned
`2026-08-19T00:57:34` against a 120-minute grace window and had already inverted to
red **40 minutes after it was authored**, with guard-4364 encoded the same hour).

The class is nasty because of its DELAY: the test passes when written and fails hours
or days later in someone else's run, where it reads as a code regression rather than a
fixture defect. Authoring cost lands on one person, triage cost on another.

**DIRECTION IS THE WHOLE DISCRIMINATOR, and a naive proximity scan does not have it.**
Measured 2026-08-26 across 1,171 test files: co-presence of an ISO literal and a `now()`
call in the same FILE flags 57 files — unusable. Tightening to ±2 lines flags 3. All
three are BENIGN, and each shows a different reason a literal near `now()` is safe:

| site | why it is safe |
|---|---|
| `core/scripts/tests/test_dt.py:68` | literals are parser INPUTS, not compared to `now` |
| `test_skill_relations_amended_at_writer.py:112` | `assert stamp > "2026-07-20T00:00:00"` — a LOWER bound against a past date grows MORE true as time passes; it can never flip |
| `mind_api/tests/test_runtime_aspirations_complete_by.py:98` | already the FIXED form (`datetime.now() - timedelta(hours=1)`); it matches only because its COMMENT quotes the literal it replaced |

So the corpus is currently CLEAN — all three known bombs were fixed — and the honest
reading of a 3-hit result is three false positives, not three defects.

    Check: no test pins an absolute timestamp as an UPPER bound or equality against a
    now()-derived value (lower bounds are safe by direction; comments are stripped, because
    the FIXED form of a past bomb usually quotes the literal it replaced).
    Bash: `py -3 core/scripts/time-bomb-test-check.py`

MEASURED at ship time (2026-08-26): `WARN: 1 possible time-bomb test(s) of 1171
scanned: core/scripts/tests/test_dt.py:68` — and that one is BENIGN (parser inputs). The
two rules above are what took the naive ±2 proximity result from 3 hits to 1: stripping
comments drops `test_runtime_aspirations_complete_by.py`, and the lower-bound rule drops
`test_skill_relations_amended_at_writer.py`. So the expected steady state is ONE known
benign hit; a SECOND hit is the signal.

If this WARNs, do not assume a defect — apply the table above first. A literal that is a
parser input, a lower bound, or quoted inside a comment is not a bomb. A literal compared
`<`, `<=` or `==` against anything derived from `now()` is.

58. **Runtime**: `state-update-audit.py`'s `_run()` helper MUST derive its default
    subprocess timeout from `RT_CURL_TIMEOUT` plus headroom, never hardcode a short
    fixed cap. Several of its callers write to own-cloud `meta/` and `world/`
    (`meta-impk.sh`, `evolution-log-append.sh`, `meta-dead-ends.sh`,
    `meta-generations.sh`, `board-post.sh`), which is exactly guard-918's scope. A
    short cap does NOT lose the write — it kills the reporter AFTER the child
    commits, so the close reports `impk_snapshot_failed` / `impk_rc: -1` for a
    snapshot that landed (guard-1091: a FAILED measurement is not a measurement of
    zero). That false negative is only harmless while `--close-key` dedup is live;
    the iteration-close advisory notes the suppression lapses once
    `do_productivity_check()` deletes the checkpoint, after which a retry
    double-weights the goal across the 5/10/20 rolling imp@k averages.
    Bash: `grep -n 'timeout=None' core/scripts/state-update-audit.py` (the `_run`
    definition) AND `grep -n 'RT_CURL_TIMEOUT' core/scripts/state-update-audit.py`
    (the derivation, guarded by `if timeout is None:` so explicit per-call timeouts
    still win). Both MUST return a hit; a bare integer default is the regression.
    Verified by g-115-8308.

59. **Static**: all THREE must return 1 against `.claude/skills/aspirations-precheck/SKILL.md` — `grep -c 'Phase 0-pre.0c.5'`, `grep -c 'branch-stall-probe.sh'`, `grep -cF 'Branch-Stall / Detached-HEAD Probe'` (the heading, which names both conditions in one line). Anchors chosen by COUNTING them first: the obvious third anchor `grep -c 'detached HEAD'` returns **3**, so a check written around it would have read REVERTED forever against a fully-present probe — the check-56 failure mode, caught here only because the anchors were run against their own target before commit. The branch-stall / detached-HEAD probe (g-115-8281) is REPORT-ONLY, which is exactly why its wiring needs a static check: a report-only surface that stops being invoked produces no error anywhere — it simply goes quiet, and quiet is what it prints when everything is fine. Same class as check 57 (rb-7741, producer-shipped-consumer-absent): "a sweep with no caller is indistinguishable from a sweep that always returns clean." The probe exists because BOTH of its conditions were already being computed and discarded — `iteration-push.sh:291-294` resolves the branch with `rev-parse --abbrev-ref HEAD`, which returns the literal string `HEAD` when detached, then logs `detached HEAD or no branch — skip` and `soft_exit 0` (fail-open SUCCESS), and `AGE_MIN` (oldest-unpushed age) is spent only on the push throttle and on a stranded-depth alarm keyed to COUNT>=25, so a shallow-but-frozen branch trips nothing. That silence is what let a rebase-detached HEAD on laptop-host run ~25h and accumulate 19 unreachable commits while the health-ledger composite read 0.9659 (g-115-8145 fixed the wedge; this probe is the detector). Behaviour controls — both firing directions plus the report-only contract asserted against the script source — are pinned in `core/scripts/tests/test_branch_stall_probe.py`. Verified by g-115-8281.

60. **Runtime**: `py -3 core/scripts/misrooted-write-check.py` MUST print `PASS`. It finds writes landing under `PROJECT_ROOT` outside every sanctioned home whose path matches a RECURSIVE `.gitignore` glob — the one class that is invisible to BOTH guards at once. The L1 hook (`path-resolution-hook.py`) does not cover `PROJECT_ROOT` paths outside the bound agent dir, and the docs used to justify that gap by asserting such paths stay git-tracked, so cruft would surface in a status check — FALSE for anything matching `**/session/`, `**/sessions/`, `**/.history/` or `**/local-paths.conf`. (Paraphrased deliberately: quoting the stale imperative verbatim would keep this file matching the very sweep that finds it, and would hand a skimmer the discredited sentence — the g-318-139 lesson.) That claim was NOT deleted by the g-115-6581 hot-path thinning as first assumed — it was MOVED out of the rule into `core/config/conventions/external-paths.md`, where grepping the rule alone read as "already corrected". It is now corrected at its real home, and this check is what makes the correction safe rather than merely quiet. Measured cost of the blind spot: a stray `core/agents/<name>/session/` sat 7 days unseen and silently narrowed `provision-from-vault.sh`'s roster glob to a single entry, so the all-empty-roster guard never fired (rb-5190). **The glob set is read out of `.gitignore` BY CONTENT, never by line number** — the filing goal cited five line numbers and four had already drifted (108→117, 137→146, 141→150, 173→182), three of them now pointing at a comment or a blank line. Exemptions carry their REASON in the script, not just a path, so the next reader can re-derive whether each still earns it; note `.claude/.history` is exempt because it is *sanctioned*, not stray (`_fileops._classify_base` recognises `PROJECT/.claude` as a first-class base and `history-list.sh` resolves snapshots there — both probe-verified), while its real defect is that NO GC sweeps it (`history.py` `cmd_prune`/`cmd_prune_legacy` and `history-vacuum-tick.sh:64` all enumerate WORLD and META only). If `.gitignore` grows a recursive glob the script has no reasoning for, it says so instead of silently narrowing its own coverage — a hygiene check whose PASS quietly means less every month is worse than none. Controls run at ship time: clean tree PASS in 0.04s over 209 dirs (excluded roots are pruned DURING the walk, so the 27k-file `core/.pycache` mirror is never descended); a planted `core/config/session/` flips it to WARN naming that path; removing the plant restores PASS; and the plant was confirmed invisible to `git status` while matching `.gitignore:146`. Verified by g-115-3225.

61. **Runtime**: The strategic-scan S4a "unexplored territory" predicate must keep BOTH halves of its 2026-09-06 recalibration, because each fails silently and produces plausible numbers. (a) It must ask the question in the TREE's namespace, not by differencing tree node keys against free-text goal categories — grep `core/config/strategic-scan-world-fallback.md` (the S4a body moved there from the skill on 2026-12-08) for `subtree_staleness_days` and `unexplored_territory`; the old cross-namespace form flagged a non-discriminating supermajority (83.3% = 60/72 on box A, 88% = 57/65 on box B) and carried no information, and under `max_signals_per_scan: 10` a permanently-firing LOW signal crowds real ones out of the cap. (b) It must traverse DOWNWARD and say so — grep the same file for ``WALK DOWN VIA `children` `` and for `POSITIVE CONTROL, print it: nodes reached == len(node_list)`. `tree-read.sh --summary` node records carry `children` but NO `parent`, so a parent-chain walk returns nothing below depth 2 and collapses every L2 subtree to size 1 on a 1,576-node tree — while still printing a believable "30 of 72 flagged at 60d". That failure is invisible without the control: the first implementation of this very fix shipped it, and only printing the subtree sizes (all 72 = 1) refuted it. If a future prose edit drops the control comment, the next author reintroduces the trap with nothing to catch it. Rationale and the full before/after table: `core/config/rationale/s4a-unexplored-territory-recalibration.md`. Verified by g-115-3996.

62. **Runtime**: The LLM-facing bounded aspirations summary must carry EVERY tier-0 row (recurring, in-progress, blocked) when built from the LIVE corpus. Check with `py -3 -c "import json,sys; sys.path.insert(0,'core/scripts'); from _compact_summary import build_summary; s,st=build_summary(json.load(open('agents/'+sys.argv[1]+'/session/aspirations-compact.json'))); print(st['dropped_by_tier'])" <agent>`. The printed map MUST NOT contain the `always (recurring/in-progress/blocked)` key. `tests/test_compact_summary_budget.py` pins the budget arithmetic on a SYNTHETIC corpus, so it stays green while the live corpus drifts out from under it. `build_summary` budgets the aspiration SHELLS before any goal row, on the premise that shells are a small fixed cost, but a shell carries its aspiration's whole `archived_census`, and `evicted_ids` grows with every eviction tick. Measured 2026-09-15 (echo, 6.8.0-139-generic): shells were 179,435 B of the 196,608 B budget, 144,224 B of it `evicted_ids` (11,462 ids). The summary kept 49 of 2,779 eligible goals and dropped 83 of 131 tier-0 rows plus all 127 pending-HIGH rows, which silently re-breaks every consumer that surveys recurring rows from this projection. Projecting `evicted_ids` to a count on the same input kept 522 goals with zero tier-0 drops. LANDED 2026-09-18 (g-115-10008, bravo): `project_shell` collapses the census id sets through `_goal_census.census_by_status` — the SSOT that already returns the legacy `by_status` baseline PLUS `len(evicted_ids[status])`, so writing its result back as `by_status` makes the projection COUNT-PRESERVING (`census_by_status` and `census_completed` read identically from the summary and the full compact) rather than merely smaller. Re-measured at the fix: shells 186,671 B → 38,648 B, rows kept 28 → 494, tier-0 dropped 110 → 0, pending-HIGH 135 → 0. This check now EXPECTS TO PASS; a failure is a regression, and the thing to check first is whether a NEW unbounded aspiration-level field has been added to the shell (the census was only the first one). It remains the live-corpus detector the synthetic test cannot be — `test_compact_summary_budget.py` now models a census too, but a seeded corpus only pins the defects it happens to model.
