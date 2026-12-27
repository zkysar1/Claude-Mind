---
name: aspirations-evolve
description: "Runs the autonomous evolution engine: assesses developmental stage, tunes config parameters, performs self-driven gap analysis, applies novelty filters, enforces caps, calibrates pattern signatures, archives strategies, runs the /forge-skill check, and curates skill health. Use whenever Phase 9 performance-based triggers fire, the user runs /aspirations evolve, or the orchestrator schedules a mandatory evolution pass. Internal sub-skill of /aspirations."
user-invocable: false
parent-skill: aspirations
triggers:
  - "/aspirations evolve"
conventions: [aspirations, pipeline, pattern-signatures, reasoning-guardrails, spark-questions]
minimum_mode: autonomous
revision_id: "skill-bootstrap-aspirations-evolve-26d9dc"
previous_revision_id: null
---

# Evolution Engine (`evolve` sub-command)

Trigger evolution check — the system evaluates its own strategy and generates new aspirations. Invoked by Phase 9 performance-based evolution triggers, or directly via `/aspirations evolve`. Covers developmental stage assessment, config parameter tuning, state reading, evolve-first aspiration review, constraint-aware rebalancing, self-driven gap analysis, novelty filter, cap enforcement, logging, profile/meta update, forge check, pattern signature calibration, and strategy archive.

---

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

### `evolve`

Trigger evolution check — the system evaluates its own strategy and generates new aspirations:

0. **Developmental Stage Assessment** (competence-based):
   ```
   # Stage-block computation is SCRIPT-ENFORCED (g-115-2624). The former inline
   # formula here (tree-leaf capability mean at depth >= 2, competence_mapping
   # EXPLORE=0.15/CALIBRATE=0.45/EXPLOIT=0.70/MASTER=0.90, stage bands
   # 0.30/0.55/0.80, exploration_budget = clamp(1 - tree_maturity, 0.15, 0.85))
   # now lives in core/scripts/_competence.py::assess_stage — the SAME math,
   # deterministic and refreshed at every curriculum-evaluate chokepoint too.
   # WHY: LLM-discretionary producers drift silent (rb-3171); this exact block
   # fired once in 2 months on zeta, pinning ZDS agents at 'exploring' with
   # forge gated and resolved_hypotheses contradicting its own sibling
   # evidence (ZDS omni code-read 2026-07-18). The one call below computes AND
   # writes: overall_stage, current_assessment.{stage,tree_maturity,
   # highest_capability,lowest_capability,exploration_budget,
   # resolved_hypotheses(=pipeline_resolved),average_competence,components,
   # evidence,producer,assessed_at}, exploration.epsilon. Do NOT re-inline the
   # math here.
   Bash: bash core/scripts/competence-assess.sh
   Parse JSON stdout → stage_assessment.{stage, tree_maturity, highest_capability, exploration_budget},
     previous.{stage, highest}, stage_changed, highest_changed
     # previous is read by the script before it writes: Read neither stage YAML here.

   If highest_changed:
     Log: "DEVELOPMENTAL UPDATE: highest_capability → {stage_assessment.highest_capability}"

   If stage_changed:
     Log: "DEVELOPMENTAL TRANSITION: {previous.stage} → {stage_assessment.stage}"

   Metacognitive self-check (every 5th goal via sq-010):
     "Based on my knowledge, accuracy, and experience — what capability level am I at?
      Does it match the computed level?"
     If divergence: log as ACCOMMODATION in schema_operations.log

   Schema operation detection:
     Read recent reflections and violations
     For each finding that contradicts existing framework:
       Log as ACCOMMODATION in schema_operations.log
     For each finding that confirms existing framework:
       Log as ASSIMILATION in schema_operations.log

   Each "log as" above is one call, never a hand Edit of the YAML:
     Bash: bash core/scripts/competence-assess.sh --schema-op <ACCOMMODATION|ASSIMILATION> --finding '<finding>'
     # Appends one dated entry; an ACCOMMODATION also sets equilibration_state
     # to "disequilibrium". Never hand-write overall_stage, current_assessment.*
     # or exploration.epsilon: the assessment owns them (g-115-2624).

   Active forgetting (tree leaves) is NOT run here: its one engine is
     /reflect-maintain Step 2.7 (tree-archive.sh). Never hand-compute retention.
   ```

0.5. **Config Parameter Tuning**:
   ```
   Read core/config/ files with modifiable: sections (tree, memory-pipeline, aspirations, skill-gaps, evolution-triggers)
   Bash: meta-read.sh config-overrides.yaml  # current overrides

   For each modifiable parameter:
     Assess: Does performance data suggest this parameter should change?
     Consider:
       - Is the tree hitting K_max limits frequently? → increase K_max
       - Is encoding_gate rejecting too many observations? → lower threshold
       - Are evolution triggers firing too often/rarely? → adjust thresholds
       - Is the consolidation budget consistently maxing out? → increase max
       - Are skills hitting max_skills ceiling? → the cap is RATCHET-DOWN ONLY:
         tighten it, or retire skills. Do NOT try to raise it. `modifiable.max_skills`
         in core/config/skill-gaps.yaml is {min: 10, max: 100, default: 100}, so the
         modifiable MAXIMUM equals the default and step 104's bounds validation
         refuses every increase. This line used to read "increase if quality is high",
         which sent readers after a change the bounds cannot express (g-115-5533).
         The one-way bound is deliberate, not an oversight: every skill's name and
         description is loaded into the system prompt at startup, so the corpus is a
         pure additive ratchet — forging adds and nothing subtracts — and a ceiling
         that can only tighten is the counter-pressure (learning-philosophy.md rule 5).
         Measured 2026-08-23: 127 dirs vs cap 100 (116 on 08-11).

     If change warranted:
       Validate new_value is within [min, max] bounds from config modifiable section
       Write override via meta-set.sh to config-overrides.yaml:
         {param}: {value: new_value, previous: old_value, changed_date: today}
       Append via meta-yaml.py append to config-changes.yaml:
         - param: "{param}"
           config_file: "{source config file}"
           old_value: {old}
           new_value: {new}
           reason: "one-line justification"
           date: "{ISO 8601}"
           session: {N}
           triggered_by: "{what performance signal prompted this}"

   Log summary: "CONFIG TUNING: {N} parameters adjusted"
   ```

0.5b. **Structural Modifiable Surfacing (S8 — tree taxonomy changes)**:
   ```
   # The `modifiable:` block above is numeric-only. Categorical / structural
   # changes (e.g., renaming an L1, adding a new L1) live in
   # `structural_modifiable:` blocks and require user approval before any
   # apply script runs. Evolution engine PROPOSES; the user GATES.
   #
   # This step surfaces strong candidates as pending-questions — never as
   # auto-writes. The candidates come from passive evidence accumulated
   # elsewhere (S1 board posts, S9 l1-pick-log).
   #
   # Trigger conditions for filing a pending-question:
   #   - The latest l1-skew-check board post carries a flagged finding
   #     (flag_reason: dominance / share_creep / empty_l1 — g-115-2455
   #     recalibration; ratio rides along as evidence, not the gate)
   #     AND no l1-taxonomy-* pending-question is currently open
   #   - OR l1-emergence-detector's S4 finds a new cluster (signal for ADD)
   #   - OR a fresh-eyes-tree briefing surfaced a candidate the user has
   #     not yet been asked about

   Read core/config/tree.yaml `structural_modifiable.l1_domains`
   IF block missing OR requires_user_approval != true:
     SKIP — feature disabled or misconfigured
   # Anti-stacking guard. FLEET-WIDE and FAIL-CLOSED (g-115-3100).
   #   --all-agents is load-bearing, not defensive: an L1 taxonomy change is a
   #   WORLD-GLOBAL structural proposal, but the questions live in per-agent
   #   files. A bound-agent read lets two agents on different boxes each see
   #   "nothing open" in their OWN file and both file competing proposals at
   #   the user. Measured 2026-07-25: the 2 open l1-taxonomy- questions belong
   #   to echo and zeta, so an alpha-bound read returns 0 and does NOT suppress
   #   while a fleet read returns 2 and does.
   #   This call previously passed --prefix to a parser that did not accept it
   #   (exit 2, EMPTY stdout), and the empty read was taken as "nothing open" —
   #   so the guard was VACUOUS and never suppressed. --prefix now exists.
   Bash: pending-questions-read.sh --all-agents --prefix l1-taxonomy- --status pending
   IF the call exits non-zero OR its output is not parseable JSON:
     SKIP — treat an unreadable probe as SUPPRESSED, never as "nothing open".
     Suppression gates fail CLOSED (guard-487); the inverse is what made this
     guard vacuous. Emit a stderr WARN so the broken probe is visible.
   IF any pending l1-taxonomy- question already open:
     SKIP — do not stack proposals; let the user clear the queue first.

   Bash: l1-emergence-detector.sh  # last 200 picks; no log = no candidates
   ADD = result.s4_new_l1_candidates. RENAME / boundary = s7_reparent_signals
     findings with signal "hot", and the latest l1-skew board post (coordination).

   IF strong candidate found:
     Compose proposal text (current state, proposed state, evidence,
     blast radius — see l1-taxonomy-changes.md "Propose" section).
     Bash: pending-questions-add.sh \
         --id "l1-taxonomy-$(date +%Y-%m-%d)-{rename|add}-{key}" \
         --question "<proposal>" \
         --default-action "no-change" \
         --priority HIGH
     Log: "STRUCTURAL PROPOSAL: filed l1-taxonomy- pending-question"
   ELSE:
     SKIP silently — no candidates ripe for proposal this iteration.
   ```

0.7. **Meta-Strategy Evaluation** *(metacognitive self-modification — the HyperAgents core)*:
   ```
   # CONTRACT CHECK: Is the agent allowed to modify meta-strategies?
   Bash: curriculum-contract-check.sh --action allow_meta_edits
   IF exit code 1 (not permitted by curriculum stage):
       Log: "META EVAL: blocked by curriculum — read-only access to meta/"
       SKIP to Step 1

   # Read current state
   Bash: meta-read.sh goal-selection-strategy.yaml
   Bash: meta-read.sh reflection-strategy.yaml
   Bash: meta-read.sh evolution-strategy.yaml
   Bash: meta-read.sh encoding-strategy.yaml
   Bash: meta-cat.sh improvement-instructions.md

   # Reads only: HIGH active rows of agents/<agent>/weakness-report.yaml, the A/A
   # decision from both experiment lists, and `context`: velocity-window.sh --last 20 --json,
   # meta-impk.sh compute --window 10 (one learning_value series, g-115-2441),
   # meta-backpressure.sh cooldown-check --window 20, meta-dead-ends.sh read --active,
   # meta-read.sh credit-assignment.yaml --json, meta-generations.sh status
   Bash: evolve-meta-inputs.sh --context  # rc 1: each `errors` line names its source (null); report unread: Read it, keep HIGH active; velocity unread: skip
   high_weaknesses = result.high_active  # HIGH active; inform meta-strategy changes
   cooldown_fields = result.context.cooldown.in_cooldown  # recently rolled back; keyed by strategy_file AND field
   active_dead_ends = result.context.dead_ends  # known-bad approaches: don't propose
   # credit_assignment: keep high-attribution parameters, prefer modifying low-attribution
   gen_status = result.context.generations
   # "Generation {gen_status.peak_generation} was peak (avg {gen_status.peak_score:.4f}). Current gen {gen_status.current_generation} at {gen_status.current_avg_lv:.4f}."

   # A/A first; no value changes while it runs (meta-strategies.md)
   IF result.aa.stuck: Log: "META ALERT: stuck experiments {result.aa.stuck}"
   IF result.aa.needed:  # null = a list unread: no A/A this pass
       Bash: meta-experiment.sh create --aa --strategy goal-selection-strategy.yaml \
           --field weights.priority --baseline {current weights.priority}

   # Evaluate: Are current meta-strategies working?
   IF imp@k is declining (result.context.impk.direction == "declining"):
       Log: "META ALERT: improvement velocity declining — review needed"
       # Diagnose: Which strategy area is underperforming?
       Bash: meta-log-window.sh --json  # newest 20 by date; rc 2: skip
       Match signals_by_event insights (no strategy_file) to
       changes_by_strategy_file to find the problematic area.

       # Propose change or A/B experiment (an A/A above counts as active)
       IF no active experiment AND a specific change is proposed:
           Bash: meta-experiment.sh create \
               --strategy {target_file} --field {target_field} \
               --baseline {current_value} --variant {proposed_value}
       ELIF specific fix is clear (high confidence) AND no A/A is active:
           # AutoContext guards: cooldown (this file AND field), then dead ends
           # (active and reviewed; a match is incremented, not set), then the set.
           # Fails closed when a check is unreadable. Log its one line.
           Bash: meta-guarded-set.sh {file} {dotpath} {new_value} --reason "{justification}"

   ELIF imp@k is stable or improving:
       Log: "META STATUS: improvement velocity stable/improving — no changes needed"

   # Active experiments (result.aa.needed null: run meta-experiment.sh list --active)
   FOR EACH row of result.aa.active past min_duration_goals (10) by total_goals:
       Bash: meta-experiment.sh status --id {exp_id}
       IF sufficient data for resolution:
           Bash: meta-experiment.sh resolve --id {exp_id}
           IF kind != "aa" AND outcome != "adopted" AND live {field} == variant_value:
               Bash: meta-set.sh {strategy_file} {field} {baseline_value} --reason "A/B {exp_id} {outcome}: restore baseline"
           IF outcome == "aa_false_signal":
               Log: "META ALERT: A/A {exp_id} crossed the noise margin; widen noise_z or min_duration_goals"

   # Update master meta-state
   Bash: meta-set.sh meta.yaml last_evaluation "$(date +%Y-%m-%d)" && meta-guarded-set.sh --bump meta.yaml evaluation_count
   ```

1. Read all state: Bash: load-aspirations-compact.sh → IF path returned: Read it (compact aspirations data), pipeline, knowledge, meta-memory, journal

1.5. **Plateau Detection & Strategic Redirection** *(AVO-inspired self-supervision)*:
   Inspired by NVIDIA AVO (arXiv:2603.24517) — detects when aspirations keep completing
   goals but learning yield is stagnating, and redirects effort to fresh directions.
   ```
   # One command routes every aspiration (read core/config/aspirations.yaml ->
   # plateau_detection inside it). It collects qualifying_asp_ids (active, both
   # sources, completed_goals >= velocity_window) and calls aspiration-trajectory.sh
   # ONCE for all of them (batch call), unwrapping a single id's flat answer. Per
   # aspiration: plateau_detected AND goals_since_inflection >= 2 * velocity_window
   # -> "redirect" (archived with aspirations-complete.sh, unless it holds a
   # recurring goal, which the data layer refuses); a more recent plateau ->
   # "explore" (HIGH "Investigate: Root causes of plateau" goal); diminishing_returns
   # below 0.80 complete -> "diminishing" (MEDIUM goal). Maintenance queues carry
   # plateau_exempt: true and never get either flag (g-115-2387): zero learning
   # velocity is a maintenance queue's normal operating point.
   # Exit 3 = store or trajectory unreadable: skip 1.5 and say so (not "no plateau").
   Bash: bash core/scripts/plateau-redirect-plan.sh --apply
   Log each action's `log` lines and its `applied` result.
   FOR EACH action == "redirect":
       invoke /create-aspiration from-self --plan with context: {plan_context}
   ```

2. **Evolve-first**: For each active aspiration, ask:
   - Should priority change based on performance data?
   - Should goals be added/removed based on what we've learned?
   - Is this aspiration still relevant or should it be archived?
   - **Scope check**: Is `scope` set? If missing, classify using create-aspiration Step 1.5 logic and set it.
   - **Merge check**: 2+ sprint-sized aspirations sharing a category may merge into one project-scope aspiration:
     ```
     Bash: merge-candidates.sh
     # Groups active sprint (or scope-less, ≤4-goal) aspirations by category; never
     # one with no category, a recurring goal or the bootstrap tag (printed apart).
     FOR EACH printed cluster you judge should merge:
         Log: "MERGE CANDIDATE: {len(cluster)} sprint aspirations in {category}"
         # Create merged project-scope aspiration with combined goals
         invoke /create-aspiration from-self --plan with:
             merge_context: {cluster asp-ids, combined titles, combined goals}
         # Retire the small aspirations (goals migrated to new aspiration)
         FOR EACH asp in cluster:
             Bash: aspirations-retire.sh --source {asp.source} {asp.id}
     ```
2.5. **Constraint-Aware Rebalancing**:
   Bash: blocker-share.sh --json  # rc 2 = unmeasured: skip
   FOR EACH b in result.blockers WHERE b.over_threshold (>30% of pending):
       Log constraint to evolution-log
       Deprioritize b.high_goal_ids HIGH→MEDIUM
       Invoke /create-aspiration from-self with constraint_context:
           blocked_resource=b.blocker_id, avoid_skills=b.skills, runnable work
       echo '<json>' | wm-set.sh active_constraints

2.75. **Portfolio Health Review** *(periodic portfolio-level assessment)*:
   The loop handles individual aspirations well (completion review, plateau detection),
   but portfolio-level drift — priority inflation, completed aspirations lingering,
   recurring goals trapped in project aspirations — requires a holistic sweep.

   The rules are a script (`core/scripts/portfolio-review.sh`; rules and their
   evidence in its docstring). It reads the full live store for both queues, never
   Step 1's compact summary (guard-4963/3694), and writes with `--source`. Two
   phases, so the priority check still runs after relocation.

   ```
   # Strategic scan may have flagged portfolio issues (it runs more often than evolve)
   Bash: wm-read.sh portfolio_health_signal --json 2>/dev/null
   IF signal exists and non-null:
       Log: "PORTFOLIO REVIEW: triggered with scan signal — inflation:{signal.priority_inflation} unarchived:{signal.completed_unarchived}"
       Bash: wm-clear.sh portfolio_health_signal  # consumed — clear for next cycle

   # --- 2.75a archive sweep + 2.75b recurring-only demotion + 2.75c candidates ---
   Bash: bash core/scripts/portfolio-review.sh --phase sweep --apply
   # JSON: archived[], flagged_recurring[], demoted_recurring_only[],
   # relocation_candidates[{id, source, recurring_goals}], counts, failures[]
   FOR EACH failure: Log "PORTFOLIO WRITE FAILED: {what} — {stderr}" and leave it;
       a refused archive (needle, supply, outcome gates) stays open by design.

   # --- 2.75c: Relocate recurring goals out of sprint/project aspirations ---
   # Recurring monitoring goals belong in the maintenance aspiration (asp-001
   # pattern); in a drained project aspiration they block archival. This is the
   # one step left to judgment.
   relocated = 0; extra_archived = 0
   FOR EACH cand in relocation_candidates:
       skipped_referenced = 0
       FOR EACH goal in cand.recurring_goals:   # full store records
           # INBOUND-REFERENCE PRECONDITION (g-115-3096): relocation copies the goal
           # under a NEW id and completes the original, orphaning every live
           # reference to the old id. The scanner splits live referents from
           # append-only narration. exit 0 = clear, exit 1 = referenced, SKIP.
           Bash: py -3 core/scripts/goal-reference-scan.py {goal.id}
           IF exit code == 1:
               Log: "PORTFOLIO RELOCATE SKIP: {goal.id} has live inbound references — leaving in place"
               skipped_referenced += 1
               CONTINUE
           new_goal = copy the goal's fields (title, description, category, skill,
               interval_hours, lastAchievedAt, achievedCount, currentStreak,
               longestStreak, priority, participants)
           new_goal.description += " Relocated from {cand.id}."
           new_goal.origin_signal = "recurring_cadence:{goal.id}"
           echo '{new_goal as JSON}' | Bash: agent-aspirations-add-goal.sh asp-001
           Bash: aspirations-update-goal.sh --source {cand.source} {goal.id} recurring false
           Bash: aspirations-update-goal.sh --source {cand.source} {goal.id} status completed
           relocated += 1
       # Archive ONLY if every recurring goal moved; a partial relocation leaves
       # live recurring work behind, so the aspiration stays open.
       IF skipped_referenced == 0:
           Bash: aspirations-complete.sh --source {cand.source} {cand.id}
           extra_archived += 1
       ELSE:
           Log: "PORTFOLIO RELOCATE PARTIAL: {cand.id} keeps {skipped_referenced} referenced recurring goal(s) — NOT archiving"

   # --- 2.75d priority-distribution check + 2.75e snapshot in the evolution log ---
   Bash: bash core/scripts/portfolio-review.sh --phase finish --apply \
       --archived {counts.archived + extra_archived} --demoted {counts.demoted} --relocated {relocated}
   # JSON: priority{active, high, warn, inflated, stale_hours}, demoted_stale[],
   # skipped_null_last_selected[], snapshot, snapshot_logged, failures[]
   ```

3. **Self-driven gap analysis**:
   ```
   # Retrieve broad domain context for gap analysis.
   # Read tree summary to identify the primary domain L1 node(s), then retrieve.
   Bash: tree-read.sh --summary
   # Pick the L1 node(s) with most children/articles as the primary domain category
   Bash: retrieve.sh --category {primary_domain_node} --depth medium
   ```
   Read agents/<agent>/self.md
   Ask: "Given this Self and the current aspirations, what is Self missing?
   What would a person with this purpose naturally want to do next that
   isn't covered? What data sources do I know about that I haven't accessed?"
   # Consolidation guard — gate aspiration creation, not the analysis itself
   Bash: consolidation-health.sh --gate gap-analysis   # reads the consolidation_health slot
   IF exit 1 (refuse) OR exit 2 (slot unreadable):
       Log: "GAP ANALYSIS: aspiration creation deferred — consolidation health {poor (avg {avg_completion:.0%}) | unreadable}. Existing aspirations need attention first."
   ELSE:
       If gap found: invoke /create-aspiration from-self --plan
         with: default_scope = "project"  # gap-analysis aspirations default to project scope
       Accept "no gap" as valid — only create when genuinely needed.

   **Meta-gap analysis**: Given the current improvement velocity and meta-log signals,
   is there a procedural gap in how I improve? Am I missing a meta-strategy for some
   aspect of the learning loop? If meta-gap found, write initial content to the
   appropriate meta/ strategy file and log via meta-log-append.sh.

   **Idea goal signal check**: `Bash: idea-clusters.sh` lists open "Idea:" goals
   grouped by category, clusters of 3+ only. Each cluster signals a potential new
   aspiration direction: consider one to explore it. Ideas are proto-aspirations.
   On exit 2, skip the check and log why.

3.5. **Convention Health Audit**:
   Evaluate the health of domain execution conventions. Are steps earning their cost?
   Are there recurring failures a convention should catch? Are pending proposals mature?

   ```
   # 3.5a: Load convention state
   Bash: source core/scripts/_paths.sh
   pre_exists=$(test -f "$WORLD_DIR/conventions/pre-execution.md" && echo "yes")
   post_exists=$(test -f "$WORLD_DIR/conventions/post-execution.md" && echo "yes")

   IF neither exists:
       Log: "CONVENTION HEALTH: no domain conventions configured — skip audit"
       SKIP to Step 4

   IF pre_exists: Read $WORLD_DIR/conventions/pre-execution.md
   IF post_exists: Read $WORLD_DIR/conventions/post-execution.md

   # 3.5b: Step utilization analysis
   # Scan recent journal/experience for evidence of each convention step executing
   Bash: journal-read.sh --recent 20
   FOR EACH convention step in loaded conventions:
       Estimate: times_relevant (step's IF condition was true), times_executed (step ran)
       IF times_relevant == 0 AND goals_analyzed >= 10:
           Log: "CONVENTION HEALTH: {convention}/{step} condition never matched in {goals_analyzed} goals — candidate for removal"
       IF times_relevant >= 5 AND (times_executed / times_relevant) < 0.50:
           Log: "CONVENTION HEALTH: {convention}/{step} skipped {skipped}/{times_relevant} times — needs clarification"

   # 3.5c: Missing convention gap detection
   # Find the guardrails that fire MOST and are universal/procedural → convention candidates.
   #
   # RANK-BASED, NOT VALUE-BASED (g-115-3098, fixed 2026-08-10). This filter used to
   # be an absolute `utilization.times_active >= 5`. times_active is a CUMULATIVE,
   # never-windowed, fleet-wide counter, so on a mature store an absolute threshold
   # stops discriminating. Measured on world/guardrails.jsonl: 822/1143 active (71.9%)
   # on 2026-07-25, 862/1315 (65.6%) on 2026-07-27, and 2067/2935 (70.4%) on
   # 2026-08-10 — where the median times_active was 10, i.e. the threshold of 5 sat at
   # HALF the median and selected the majority BY CONSTRUCTION. Emitting 2067
   # "candidates" is operationally identical to emitting none: nothing triages that
   # list, so the sub-phase produces no signal and its silence reads as "no convention
   # gaps exist". Pattern signature sig-27 (cumulative-counter-saturation-needs-windowing).
   #
   # WHY TOP-N RATHER THAN WINDOWING — and the answer is NOT "windowing is better but
   # unavailable". WINDOWING THIS COUNTER CANNOT WORK, for a reason that outlives any
   # telemetry you might add. times_active is incremented by guardrail-check.py on
   # KEYWORD-SCAN MATCHES, not on genuine fires: the precheck mass-matches tens of rules
   # every iteration, which is why the top entries sit in the thousands. The framework
   # already reached this conclusion once and acted on it — core/scripts/weakness-signals.py
   # computes a windowed baseline-delta over exactly this field, and its guardrail_signals
   # output was RETIRED from /reflect Step 5.55 consumption (g-115-2141, re-applied by
   # g-115-2470) with the note that "even a windowed delta carries no genuine-fire
   # information". Its stated re-add condition is a real-fires field distinct from
   # keyword-scan matches. That field does not exist, so a windowed 3.5c would be a more
   # expensive way to rank the same noise.
   #
   # So do NOT "upgrade" this sub-phase to windowing on the strength of the saturation
   # story alone — the saturation is real and the windowing cure is not. What top-N buys
   # is honest and bounded: it cannot saturate by construction (the candidate count is N
   # whatever the values grow to), it needs no new telemetry, and it puts a triageable
   # slate in front of the universal/procedural judgment that actually decides. The
   # ranking signal remains scan-volume, which is a proxy — that limitation is inherited
   # from the counter and is not repaired here.
   #
   # ORDER IS LOAD-BEARING — rank the whole active store FIRST, take the top N, and
   # only THEN drop the already-proposed. The reverse (drop-then-rank) refills the
   # slate from further down the list every pass and eventually proposes the entire
   # store — the same saturation on a slower clock. Rank-first CONVERGES: once the
   # genuine head is proposed the sub-phase goes quiet and re-fires only when a new
   # guardrail climbs into the top N. That quiet is a real measurement; the current
   # silence is structural.
   #
   # rb-245 pre-read gate: verify schema before aggregating. If the gate fails,
   # SKIP this sub-phase (3.5d continues). Do NOT --override: fix field paths instead.
   # The probe covers EVERY field the emission template reads, not just the ranking
   # key — guard-1665 step 2 (confirm the projection actually returns each field a
   # filter/template reads). This is what the pre-fix template violated: it read
   # guard.title (17.3% present), guard.description (0/2935 — the field does not
   # exist in this schema at all) and guard.when_to_use.conditions (4.7%), so it
   # would have emitted a null title, the literal string "IF None:" and a null action
   # for ~92-100% of records had it ever fired.
   Bash: source core/scripts/_paths.sh && bash core/scripts/audit-schema-gate.sh \
           --jsonl-path "$WORLD_DIR/guardrails.jsonl" \
           --field-names "utilization.times_active,rule,when_to_use,action_hint"
   # Rank, top N, drop the already-proposed, build and check each proposal: one
   # command, read-only. It reads the bound from core/config/aspirations.yaml at
   # run time, as `config-get.sh aspirations modifiable.convention_learning.promotion_top_n.default`
   # does, meta overrides included (never re-hardcode it, guard-2805), ranks the WHOLE active store by utilization.times_active DESC,
   # takes the top N and ONLY THEN drops guardrails already named in
   # convention-changes.jsonl (RANK FIRST, see above). Fields, from what this
   # schema carries: title = rule[:80]; action = action_hint, else rule;
   # condition from when_to_use's string, conditions or category shape. A
   # candidate with any empty field is REFUSED, never emitted: a degenerate
   # proposal is worse than none, since 3.5d can auto-apply it (and a raw-object
   # repr never counts as a condition). Exit 3 = store unreadable: skip 3.5c.
   Bash: bash core/scripts/convention-gap-candidates.sh
   Log its `line`. Log each `refused` entry as "CONVENTION GAP: REFUSED ..." (a
   finding about the GUARDRAIL, not a bug: it carries no when_to_use trigger).
   FOR EACH entry in `candidates`:
       IF its rule is universal (applies to most goals) AND procedural (a step to perform):
           Log: "CONVENTION GAP: guardrail {id} fires frequently ({times_active}x) and is procedural — convention candidate"
           target = "pre-execution" if rule maps to pre-execution else "post-execution"
           # Appends the promote_guardrail line (source evolve-health-audit,
           # confidence 0.7, status pending), rebuilt from the store, re-checked.
           Bash: bash core/scripts/convention-gap-candidates.sh append --guard {id} --target {target}
   # ACCEPTANCE (g-115-3098 outcome g): judge this sub-phase by the CONTENT of what it
   # emits, never by the candidate COUNT. A count in single digits proves nothing if
   # every proposal is null-filled — that was the pre-fix failure mode exactly. The
   # direct catch metric is the chain OUTPUT artifact: entries in
   # $WORLD_DIR/conventions/convention-changes.jsonl carrying source="evolve-health-audit"
   # (guard-1665 step 1b). That count was 0 across the store's entire history at fix time.
   #
   # CAPACITY (measured 2026-08-10): pre-execution.md 7 steps, post-execution.md 9 —
   # against convention_learning.max_steps_per_convention default 8, post-execution is
   # already OVER and pre-execution has one slot. Deliberate decision, do not "fix" by
   # raising the cap or displacing a step: 3.5d's existing pending_capacity flag is the
   # correct behavior. A saturated convention is a real signal that a human should
   # decide what to REMOVE; auto-raising the cap converts that signal into unbounded
   # growth (learning-philosophy.md rule 5 — the complexity ratchet).

   # 3.5d: Pending proposal review — auto-apply mature proposals
   IF file_exists($WORLD_DIR/conventions/convention-changes.jsonl):
       Read convention-changes.jsonl
       Bash: config-get.sh aspirations modifiable.convention_learning.auto_apply_confidence.default (else 0.8)
       pending = [c for c in changes where c.status == "pending"]
       FOR EACH change in pending:
           IF change.confidence >= auto_apply_confidence OR change.reinforcement_count >= 2:
               # Read target convention, check for duplication and cost cap
               current_step_count = count steps in target convention file
               max_steps = aspirations.yaml → convention_learning.max_steps_per_convention (default 8)
               IF current_step_count >= max_steps:
                   Update change.status = "pending_capacity" in convention-changes.jsonl
                   Log: "CONVENTION HEALTH: proposal '{change.proposed_step.title}' mature but at capacity — flagged"
               ELIF proposed step overlaps with existing convention step:
                   Update change.status = "rejected" in convention-changes.jsonl
                   Log: "CONVENTION HEALTH: proposal '{change.proposed_step.title}' overlaps existing — rejected"
               ELSE:
                   Bash: source core/scripts/_paths.sh && bash core/scripts/history-save.sh "$WORLD_DIR/conventions/{change.target}.md" {agent_name} "Evolve: auto-applying convention step"
                   Edit $WORLD_DIR/conventions/{change.target}.md:
                       Append step at appropriate position
                   Update change.status = "applied" in convention-changes.jsonl
                   # Retire subsumed guardrails
                   FOR EACH guard_id in change.source_guardrails:
                       Bash: guardrails-update-field.sh {guard_id} status retired
                   Log: "CONVENTION APPLIED: '{change.proposed_step.title}' added to {change.target} (confidence {change.confidence}, reinforcements {change.reinforcement_count})"

   # 3.5e: Cost-benefit review — flag underperforming steps
   FOR EACH convention step:
       IF step has been active for 20+ goals AND rarely helpful (efficiency ratio < 0.1):
           Bash: echo "I decided to drop convention step '{step_title}' ({convention}) next cycle unless it improves: {times} runs, few failures prevented. Override if you disagree" | bash core/scripts/board-post.sh --channel decisions --type decision --tags convention-audit
           # evolve_asp = strategy.goals.target_aspiration

   # 3.5f: Log health snapshot
   echo '{"date":"<today>","event":"convention_health_audit","details":"pre_steps:{N} post_steps:{N} utilization_flags:{flag_count} gap_candidates:{gap_count} pending_proposals:{pending_count}","trigger_reason":"evolve-convention-audit"}' | bash core/scripts/evolution-log-append.sh
   ```

4. **Interestingness filter** (OMNI-EPIC two-stage): All aspiration creation in evolve
   routes through `/create-aspiration`, which runs the two-stage interestingness filter
   (Stage 1: generation-time criteria, Stage 2: post-generation archive comparison).
   See create-aspiration Step 5. No separate filtering needed here.
5. **Aspiration cap enforcement**: `Bash: aspiration-cap-plan.sh --apply` (and
   `--source agent`). It applies the one cap rule create-aspiration Step 5 also uses:
   lowest priority, then oldest; never an aspiration holding a recurring goal, never an
   `asp-xw-*` cross-world import (guard-2829: an inbound queue whose single-goal,
   never-selected shape the retire branch would discard); retire when never started
   (no completed goal, `last_selected` null, never `last_worked`, g-115-3097), else
   complete; then one archive sweep. `still_over` true means refusals left it over the
   cap: log it, never exceed the cap with new aspirations.
6. Log all changes via `echo '{"date":"...","event":"...","details":"...","trigger_reason":"..."}' | bash core/scripts/evolution-log-append.sh` with:
   - `date`, `event`, `details`, `trigger_reason`
   - `aspirations_created`, `aspirations_completed`, `aspirations_archived`
   - Update last_evolution timestamp: `Bash: aspirations-meta-update.sh --source {asp.source} last_evolution "$(date +%Y-%m-%d)"`

   **ANNECS metric update** (OMNI-EPIC-inspired open-ended progress tracking):
   ANNECS = Accumulated Novel Aspirations Created and Solved. Count this cycle's two
   numbers (yours to judge), then one call does the bookkeeping:
   ```
   created = aspirations CREATED this cycle that passed the interestingness filter
   solved  = aspirations COMPLETED this cycle with learning artifacts
             (tree node updates, pattern signatures or reasoning-bank entries)
   Bash: annecs-update.sh --created {created} --solved {solved} --source {asp.source}
   # Reads annecs_created/annecs_solved from the meta, adds, and SETs both back:
   # meta-update is a set, not an increment. Appends the annecs_update evolution-log
   # entry with ratio and trend (last two entries' ratios plus this one).
   # 0 and 0 writes nothing. Exit 2: its error says which write did not land.
   IF stagnation: Log "ANNECS STAGNATION: novel aspiration solve rate declining"
                  (aspiration quality; the interestingness filter may need tuning)
   ```
7. Update `agents/<agent>/profile.yaml` if strategy parameters change
8. Update `meta/meta-knowledge/_index.yaml` with any new self-model insights
9. **Forge check**: Audit registries, then create goals for forge-ready gaps:
   - **Integrity audit**: invoke `/forge-skill check` (orphan detection, tree cross-check)
   - **Curriculum contract gate (g-115-1801)**: `Bash: curriculum-contract-check.sh --action allow_forge_skill`.
     IF exit code 1 (forging not permitted by the current curriculum stage): SKIP the entire
     forge-ready loop below and continue to Skill Curation. This is the stricter gate `/forge-skill`
     enforces at its OWN Step 1 — filing a forge goal now would only ABORT there, queuing
     un-executable work. The developmental-stage check below is a SEPARATE, complementary axis
     (competence-based); dev-stage >= EXPLOIT can pass while the curriculum contract still blocks,
     so gate on BOTH. (Mirrors the `allow_meta_edits` contract check already used at Step 2's META
     EVAL above.) Log one line: `"FORGE CHECK: curriculum blocks allow_forge_skill at {stage_name} — skipping forge-ready loop"`.
   - **Forge-ready gap → goal creation** (the scripts read the gap store; never read it whole here):
     1. `Bash: skill-gap-deferral-recheck.sh --apply-all` (exit 2: store unreadable, skip the loop).
        It re-checks every `deferred-to-goal` gap's tracker (a deferral must not suppress forever,
        reclaim-routed-work.md rule 3) and writes each verdict needing no judgment: no tracker or
        a `skipped`/`expired` one → `registered`; completed → `satisfied-by-extension`; live or
        UNREADABLE stays (fail CLOSED, guard-487). QUEUE-LOCAL IDS: it probes as
        `MIND_AGENT=<gap.registered_by>`. On each TITLE-CHECK line (an agent-queue row): if
        `row_title` is the work `resolution_note` names, run
        `skill-gap-deferral-recheck.sh --apply {gap.id} --title-confirmed`; otherwise leave it
        (UNREADABLE). WARN on FAILED.
     2. Readiness gate, the one `/forge-skill` Step 1 runs (g-115-9042):
        `Bash: bash core/scripts/forge-gate-check.sh --all` (exit 2: skip). It BLOCKs the
        suppressing statuses `forged`, `dismissed`, `satisfied-by-extension` and `deferred-to-goal`
        (declared in `core/config/skill-gaps.yaml` `gap_statuses`), and does the
        **Registry cross-check (g-326-09 incident)**: a `world/forged-skills.yaml` row with
        `gap_ref: {gap.id}` BLOCKs the gap, and an unreadable registry BLOCKs every gap.
        WHY: core/config/rationale/forge-skill-gates.md.
     3. For each PASS or WAIVED line:
       - Route to target aspiration (current → matching category → `/create-aspiration from-self`)
       - `Bash: forge-ready-file.sh --gap-id {gap.id} --procedure-name "{gap.procedure_name}" --source {source} --asp-id {asp.id} --gate-checked --trigger-reason evolve-forge-check --details "Gap {gap.id} met criteria in evolve Phase 9.2"`
         It runs the live-store dedup (exact origin_signal `"idea:forge-ready-{gap.id}"` plus the
         legacy `"Forge skill: {gap.procedure_name}"` title; g-115-2284; the in-context compact is
         doubly stale), files the canonical goal (no datestamp suffix; outcome WHY:
         rationale/forge-ready-filer-outcome.md), reads it back with one retry (own-cloud can
         swallow a write, msg-20260714-213836-echo-3288) and appends the evolution-log row.
         Probe errors fail CLOSED (guard-487): a missed filing re-detects next evolve pass; a
         cross-box duplicate does not self-heal. WARN loudly on probe_error, add_failed or
         readback_failed.
     4. Disposition sweep (g-378-18129): high-value gate-passing gaps with no
        open forge goal and no disposition must be surfaced, not left to pile up.
        `Bash: bash core/scripts/skill-gap-disposition-sweep.sh` (rc 1 = undecided
        remain: WARN + file a forge goal or record a disposition; rc 2 = skip).
        Rule SSOT: core/config/skill-gaps.yaml `disposition_sweep`; WHY:
        core/config/rationale/forge-gap-disposition-sweep.md.

### Skill Curation (Step 9.5 — after forge check)

Quality-based skill curation using five-dimension evaluation data.
See `core/config/conventions/skill-quality.md` for dimension definitions.

```
# Reads quality_thresholds (skill-gaps.yaml), runs skill-evaluate.sh underperforming
# --threshold <retirement_floor>, and per skill (key `skill`, g-115-1403; `forged`
# from the record, g-115-6720) plans HOLD (too few evaluations), SKIP (an active
# goal already names it), RETIRE (forged, overall under the floor, no pending goal
# uses it), IMPROVE (forged otherwise) or BASE. --file files RETIRE/IMPROVE goals.
Bash: skill-curation-plan.sh --aspiration {evolve_asp} --file
Log its SKILL CURATION lines. For each SKILL ALERT (a base skill, which cannot be
retired), decide whether to file an Idea goal for a better forged alternative.

# Quality bar tightening: if average skill quality is high, raise expectations
Bash: skill-evaluate.sh report
avg_quality = parse summary.avg_overall
IF avg_quality > 0.80 AND summary.total_skills_evaluated >= 5:
    Bash: meta-read.sh skill-quality-strategy.yaml
    IF review_threshold < 0.60:
        # DEAD-END GUARD (g-115-4938, 2026-08-04). This write is a meta-strategy
        # threshold change like any other, so it needs the SAME guard Step 0.7
        # already applies to its own writes — it did not have one, and the value
        # it hardcodes is a REGISTERED dead end. Measured this pass: de-004
        # (skill-quality-strategy.yaml / review_threshold / 0.6) carries
        # failure_pattern "Rolled back 2 times" and times_matched 5, while the
        # live file sits at review_threshold 0.5 and avg_quality reads 0.9706 —
        # so the unguarded branch fires EVERY evolve pass and had already made
        # five attempts at a twice-reverted value. The guard is the fix; do NOT
        # "fix" this by raising the literal, which only renames the dead end.
        # It runs Step 0.7's guards itself (cooldown, then active AND reviewed dead
        # ends), since Step 0.7 is SKIPPED whole when curriculum-contract-check.sh
        # denies allow_meta_edits. Log its line as "SKILL CURATION: <line>"; a
        # blocked-dead-end leaves the bar at {review_threshold}.
        Bash: meta-guarded-set.sh skill-quality-strategy.yaml review_threshold 0.60 \
            --reason "Average quality {avg_quality} supports higher bar"
```

### Skill Discovery Audit (Step 9.5.5 — after Skill Curation)

Behavioral counterpart to per-execution Skill Curation above. Per-execution
quality scoring cannot detect the rb-314 failure mode: a skill that never
fires produces zero evaluations, so the five quality dimensions have no data
to score. This step measures absence of invocation against time-since-forge
and prior-rate-of-use, then files Investigate/Idea goals for skills past
their action window. Static authoring counterpart (description quality,
XML-safety): already enforced by verify-learning Section FSR-D — do NOT
duplicate here.

`bash core/scripts/skill-discovery-plan.sh --file` runs
`skill-discovery.sh flagged --action-required-only`, reads
`meta/skill-discovery-strategy.yaml` (target aspiration, priority per status,
`type_triage`), and per flagged skill prints one line:
- `SKIP`: an active goal (pending, in-progress, blocked, candidate) already
  names the skill in its title or description. One follow-up at a time; a
  resolved goal does not block re-filing.
- `ADVISORY`: a `utility`-type wrapper skill. Its zero counts are weak
  evidence (direct Bash calls are invisible to every invocation source,
  g-115-2289), so nothing is filed; check companion-script health via
  infra-health or consuming goals if in doubt.
- `FILE`: an Investigate (silently_undertriggering) or Idea (cold_after_use,
  declining) goal, filed with the script's triage hints in its description,
  plus a `discovery-audit-fire` evolution event.

Without `--file` it only prints the plan. Exit 2 means an input could not be
read or a filing failed (stderr names what was already filed): report it.

Calibration caveat: a flagged skill is "zero invocations across all logged
sources," an UPPER BOUND on real silence. Under-logging is indistinguishable
from genuine silence; the triage hints in each filed goal direct the agent to
rule it out first (`known_blind_spots` in the strategy file).

### Pattern Signature Calibration (during evolve or weekly)
# rb-245 pre-read gate: verify schema before aggregating. If the gate fails,
# SKIP this calibration block (other sub-phases continue). Do NOT --override:
# fix the field paths below instead.
`source core/scripts/_paths.sh && bash core/scripts/audit-schema-gate.sh \
        --jsonl-path "$WORLD_DIR/pattern-signatures.jsonl" \
        --field-names "outcome_stats.accuracy,outcome_stats.total,outcome_stats.confirmed"`
(`utilization.retrieval_count` REMOVED 2026-07-30, g-029-82: absent on all 19 records
then live, so it blocked this gate on every run. The three fields above were verified present.)

`bash core/scripts/pattern-signature-calibrate.sh` applies the calibration rules to every
active signature and prints only the flagged ones, with the counts behind each:
**tighten** (accuracy < 0.80, total >= 3), **stale** (total == 0, more than 10 sessions
since `created_session`; consider loosening) and **graduate** (confirmed >= 5, accuracy
>= 0.90). Tighten and stale fire only on signatures with a `last_matched` stamp. It writes
nothing; rc 2 means the store could not be read, never zero flags. Why each rule reads as
it does, why GRADUATE is exposed to seeded counters, and why the old `retrieval_count`
rule stays retired: the script's docstring. Never prune on a low `total` unless
outcome-recording is wired for that pattern (guard-575, or a `sig-NNN` auto-probe).

For each flagged signature:
1. **Run the guard-4715 history check first** (`history-list.sh` + `history-field.sh`, per its action_hint): grew ⇒ calibrate; fell or `(dropped)` ⇒ hold.
2. Tighten or stale: propose specific condition changes
3. Update `validation_status` based on current stats
4. Log changes to pattern calibration via `echo '{"date":"<today>","event":"pattern_calibration","details":"{signature id}: {condition change} -> validation_status {status}"}' | bash core/scripts/evolution-log-append.sh`

### Gate Registry Parity Check (before retirement evaluation)
Run `bash core/scripts/gate-parity-check.sh --days 30 --output human` FIRST; on exit 1 restore parity — detail: `load-conventions.sh gate-parity-check`.

### Gate Retirement Evaluation (during evolve or weekly)
Phase 5 of the gate audit/retirement plan — gate-side parallel of Pattern
Signature Calibration above. Reads `meta/gate-firings.jsonl` +
`core/config/gates.yaml` and produces per-gate recommendations.

`bash core/scripts/gate-retirement-plan.sh --journal` runs
`gate-retirement-eval.sh --output json` and prints one filing plan. With `--journal`,
`evolution-log-append.sh` receives each actionable record as a `gate-eval-recommendation` event
(daemon-routed, fleet-shared). Never append to
`meta/gate-eval-recommendations.jsonl` by hand: it is a frozen legacy file and a
raw shell append there is box-local (g-115-1971, guard-996).

For each `FILE` line, file the goal exactly as printed (type, priority, title,
description) via `aspirations-add-goal.sh`. For each `SKIP` line, an open goal
already names the gate: wait for it to resolve before re-flagging (one goal per
gate per pass). The plan follows these rules, documented in the script's
docstring:
- `retire` → Investigate goal. Do NOT auto-delete: gate code paths often have
  downstream consumers; review first.
- `tighten` / `widen` → Idea goal (`widen` quotes the gate's `fn_description`).
- `investigate` → split on the evaluator's own `fail_open_recent_causes`
  (g-115-9677): a `gate_error` fault is HIGH, an unattributed cause is MEDIUM,
  an all-noop guard whose `fn_cost` outranks `fp_cost` is a MEDIUM Idea on its
  scope. Never HIGH on the `fail_open` counter alone (g-029-82); a designed
  decline (JSONDecodeError on empty stdin) is not recommended at all.
- `inert_candidate` → Investigate goal quoting the stale prior recommendation.

Exit 2 means the evaluation or the world aspirations could not be read, or an
evolution-log append failed: report it and do not file from a partial plan.

### Strategy Archive
When a strategy changes during evolution:
1. Record the old strategy in `meta/strategy-archive.yaml`:
   - strategy name, category, active_from, active_to
   - performance data (accuracy, sample_size, roi_pct)
   - superseded_by (new strategy name + reason)
   - evolution_trigger (which trigger caused the change)
   - session_archived
2. This preserves history for rollback decisions and performance comparison.

### Curriculum Evaluation (after strategy archive)

Evaluate curriculum graduation gates and promote if all pass.

```
Bash: bash core/scripts/curriculum-evaluate.sh   (read-only)
invoke /curriculum-gates ONLY IF all_passed:true AND next_stage non-null
  (promotes through guard-33). Else skip it: error, configured:false,
  terminal_stage or gates failing need no action.
```

### Maintenance Cadence Write (before return)

Before returning to the caller, write the wall-clock timestamp to the maintenance
cadence slot. The aspirations loop Phase 8.8 reads this to decide whether a
time-based evolution fire is due on subsequent iterations. Any evolve invocation
(cadence-triggered, performance-triggered, all-blocked idle, maintenance tick)
updates the clock — preventing double-fires.

```
py -3 core/scripts/loop-state-bump-counters.py --evolution-fired
# Single writer (rb-254, g-115-1561): one locked write stamps last_evolution_at_time
# and evolution accumulators. ONLY if it prints no `stamped` line, or NOT STAMPED:
echo '"'"$(date +%Y-%m-%dT%H:%M:%S)"'"' | bash core/scripts/wm-set.sh last_evolution_at_time
```

### Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.

### Chaining

- **Called by**: `/aspirations` orchestrator (Phase 9 evolution triggers)
- **Calls**: `aspirations-complete.sh --source`, `aspirations-retire.sh --source`, `aspirations-add-goal.sh --source`, `aspirations-update.sh`, `aspirations-update-goal.sh`, `agent-aspirations-add-goal.sh`, `aspirations-meta-update.sh --source`, `wm-read.sh`, `wm-clear.sh`, `/create-aspiration`, `/forge-skill check`, `/curriculum-gates`
- **Reads**: Working memory (`portfolio_health_signal` — written by strategic scan S3c)
- **Source routing**: All `aspirations-*.sh` calls receive `--source {asp.source}` from the aspiration's compact data

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
The terminal action is the `--evolution-fired` bump (or its wm-set fallback) or the last
`aspirations-*.sh` call. Never end with a text summary of evolution decisions.
