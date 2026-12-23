<!-- Body of /reflect's --full-cycle mode (Phases A to C). Moved verbatim from .claude/skills/reflect/SKILL.md (LLM reduction, research item 43, 2026-12-18) so the other modes stop loading it. Read only when /reflect runs with --full-cycle. -->

Run all reflection modes in sequence. This is the comprehensive learning pass.

# Phase A: Outcome Reflection
1. Bash: wm-read.sh micro_hypotheses --json → if non-empty, invoke /reflect-on-outcome Mode: Batch Micro
   # ⚠ RUN THIS BEFORE ANY STORE-MINING STEP — THE ORDER IS LOAD-BEARING, NOT
   # COSMETIC. Resolved micro-hypotheses are where THIS agent records fixes it
   # has already shipped. Every store you mine later (rollback_history,
   # changelog, alert logs, pipeline) is a DATED HISTORICAL LOG, so a fix that
   # landed mid-window leaves pre-fix entries sitting in it that read exactly
   # like current state. The micros are the fix-date index that disambiguates.
   # MEASURED 2026-08-19 (echo, fire #104): mining backpressure
   # rollback_history first produced a HIGH finding + guardrail + filed goal
   # asserting roi_history and adversarial_review counters were being reverted
   # live. Micro #8 in this very slot — outcome CONFIRMED, resolved
   # 2026-08-17T14:45 — recorded that fire #101 of THIS SAME GOAL had shipped
   # the allowlist that fixed it, production-verified. The guardrail and goal
   # had to be rewritten and the goal downgraded HIGH -> LOW. Reading this slot
   # first costs one wm-read and would have scoped the finding correctly the
   # first time. (rb-2585 / rb-1204 — compare against fix dates before
   # investigating; guard-3399 for the inverse direction.)
1.5. invoke /reflect-on-outcome Mode: Execution for goals completed this session with notable outcomes
     (only if not already reflected via --on-hypothesis pathway — check goal IDs)
1.75. invoke /reflect-maintain Mode: Curate Aspirations (groom stuck goals before reflecting on hypotheses)
   # A PEER'S RECENT PASS IS NOT A REASON TO SKIP THIS STEP. The 1a sweep takes
   # the OLDEST stale goals, and each KEEP writes a progress_note datapoint, which
   # refreshes `last_modified`. So the next pass evaluates a DISJOINT trio; it does
   # not repeat the last one.
   # Measured 2026-09-29, zeta (fire #117):
   #   - Echo's 09:0x trio (g-115-3369 / 4278 / 4693) had already left the stale set.
   #   - A pass 5h later evaluated g-115-3496 / 7120 / 5320, and found g-115-5320's
   #     damaged set narrowed from 4 to 2.
   #   - The append set g-115-3496 last_modified to 14:17:53.
   # Fire #116 skipped this step "(echo ran it 23:16)" on the opposite premise.
   # Skipping forfeits a trio; it saves no duplication.
2. Bash: bash core/scripts/hypothesis-corpus.sh --stage resolved,archived --reflection --out agents/<agent>/temp/reflect-queue-<timestamp>.json
   # Per stage: records, `reflected` present n/N (the rb-245 probe), scoreable and reflectable-unreflected,
   # then the total and the first 10 ids. Exit 4 = INVALID RUN (a control failed, unreflected_reconcile
   # against `pipeline-read.sh --unreflected` included): stdout is empty, never read it as a zero.
   # Only reflectable-unreflected is work; the EXPIRED / UNRESOLVABLE / no-outcome mass carries no ABC input.
   # The count is a race between peer resolution and peer drainage, not a regime: size the step to this
   # reading and do not rewrite the expectation from it. A large reading is not automatically much work.
   IF reflectable-unreflected > 0, CHECK OWNERSHIP BEFORE CHAINING (g-001-08's shared target, guard-2676):
     Bash: py -3 core/scripts/reflection-ownership-split.py --stdin < <that --out file>
     chain ONLY split.mine + split.unowned + split.reclaimable; split.held is an ABSTENTION,
     never chained: a live owner's record reflected anyway races a conflicting chain.
   # ROUTE NOTHING. Owned FIVE times over: g-115-4335, g-115-4558, g-115-6338, g-115-6543, g-001-08.
   # Attach a fresh measurement to the newest rather than filing #6 (rb-5818).
   # The dated readings behind this step: core/config/rationale/full-cycle-reflection-census.md.
3. For each unreflected hypothesis:
   invoke /reflect-on-outcome Mode: Hypothesis with: hypothesis-id
# Phase B: Self-Model Reflection
4. invoke /reflect-on-self Mode: Extract Patterns
5. invoke /reflect-on-self Mode: Calibration
# Phase C: Maintenance
5.5. invoke /reflect-maintain Mode: Curate Memory (light sweep scoped to categories touched this session)
5.55. **Weakness Analysis (AutoContext-inspired)**:
     # Only runs during --full-cycle. 3 CONSUMED signal sources: pattern_signatures
     # (windowed), experience, backpressure. The guardrail times_active source is
     # RETIRED (g-115-2141, re-applied by g-115-2470): the script still computes
     # guardrail_signals[] for its baseline; do NOT consume them.
     # weakness-signals.py runs the rb-245 schema gates, reads all three sources,
     # windows them, counts backpressure EVENTS (rows by rolled_back_at, chained),
     # and writes signal_baseline, last_analyzed and analysis_count in one write.
     # Call it ONCE per pass. Why: core/config/rationale/weakness-analysis.md
     Bash: py -3 core/scripts/weakness-signals.py --agent $MIND_AGENT
     Parse JSON: seeded, signals[], n_signals, signature_signals[], backpressure, experience, window_start, notes
     # READ `notes` FIRST: the only channel that tells a degraded run (failed read,
     # failed schema gate, unparseable report) from a clean zero (g-115-4974).
     IF notes is non-empty:
         Output: "▸ ⚠ Weakness signals DEGRADED: {notes} — the zero below is NOT a clean; fix the named cause before reading any count"
         # Repair, then re-run, before treating any signal count as evidence.
     IF seeded == true:
         Log: "▸ Weakness signals: baseline seeded — windowed signals available from the next analysis"
     # experience.field_absent == true: relative_advantage is on none of the records,
     # so that source is inert (rb-8048, g-115-5115), not "no negatives"; file nothing.
     # One backpressure signal is one EVENT (backpressure.events), not one row.
     signals = the script's signals[]   # n_signals of them
     weaknesses, needs_goal = the script's (the report's list; HIGH active ids with no goal_id)
     # weaknesses null = report unreadable (see notes): write nothing below

     # Synthesize weaknesses from signals
     IF len(signals) >= 2:
         # Detect weakness types
         # regression: declining performance in a category over time
         # stagnation: category with many goals but no capability improvement
         # dead_end: same approach keeps failing (feeds into dead end registry)
         # systematic_bias: agent consistently over/under-estimates

         FOR EACH detected weakness:
             IF its description matches one in weaknesses: confirm += [that id]
             ELSE: add += [{type: detected_type, description: synthesized_description,
                 evidence: {pattern_signatures: [sig IDs], guardrail_triggers: [guard IDs],
                     experience_ids: [exp IDs], meta_log_entries: count_of_relevant},
                 severity: HIGH if regression/dead_end else MEDIUM}]

         # Create investigation goals for HIGH-severity active weaknesses
         FOR EACH weakness in needs_goal, and each HIGH entry in add:
             # Dedup: live store, any status; not the bounded compact summary (g-115-6720)
             Bash: aspirations-query.sh --title-contains "<2-3 tokens of weakness.description>"
             Bash: the same query with --description-contains "<differently worded tokens>"
             IF neither returns a goal covering "Investigate: {weakness.description}":
                 goal_json = {
                     title: "Investigate: {weakness.description (60 chars)}",
                     status: "pending", priority: "MEDIUM",
                     skill: null, participants: ["agent"],
                     description: "Weakness detected by aggregated failure analysis.\nType: {weakness.type}\nEvidence: {weakness.evidence}\nDiscovered by: Step 5.55 Weakness Analysis",
                     origin_signal: "investigate:weakness-{weakness.type}"
                 }
                 # Route to most relevant aspiration
                 target_asp = aspiration matching weakness category, or most recent active
                 echo '<goal_json>' | bash core/scripts/aspirations-add-goal.sh {target_asp}
                 set_goal[weakness.id] = created_goal_id   # an add entry: its goal_id field
                 Output: "▸ WEAKNESS ANALYSIS: Created investigation goal for {weakness.description}"

     IF confirm, add or set_goal is non-empty:   # one call; it sets ids, dates, counts, status
         py -3 core/scripts/weakness-signals.py --agent $MIND_AGENT --update-weaknesses - <<'EOF'
         {"confirm": [...], "add": [...], "set_goal": {...}}
         EOF
         # Nonzero = refused whole, nothing written: fix what it names, re-run.

     Output: "▸ Weakness analysis: {len(signals)} signals, {new_weakness_count} new weakness(es), {goal_count} investigation goal(s)"
5.7. **Meta-Reflection ROI Tracking**:
     For each reflection mode invoked in this cycle, track:
     - Did it produce a reasoning bank entry, guardrail, or pattern signature?
     - Did it add an encoding queue item?
     - Did it change a belief or knowledge node?
     Pass the two counts (what counted as an artifact is your call):
     Bash: reflection-roi-record.sh --modes-invoked <N> --artifacts <N> [--note "<one line>"]
     It appends {date, modes_invoked, artifacts_produced, roi, session} to
     reflection-strategy.yaml roi_history in ONE locked cycle and checks the
     list grew by exactly one, so there is no read-back to misread and nothing
     to retry (fire #110's duplicate row came from a failed VERIFICATION, not a
     failed write). It keeps the last 20 in place (g-115-4231; roi_history is
     the index, the journal the archive), evicting an entry only after
     journal-read.sh --date shows that date's journal entry; an unjournaled one
     is kept and named in kept_unjournaled: write its journal entry, and the
     next run evicts it (archive before delete). Then it does 5.8. Log its line.

5.8. **Reflection Quality Consolidation (MR-Search Priority 2)**:
     reflection-roi-record.sh (5.7) recomputes reflection_effectiveness_by_type
     from reflection_quality_log: per type (execution, hypothesis, spark) total,
     effective (helpful == true) and rate (0.0 when total is 0), written with
     meta-set.sh reflection-strategy.yaml reflection_effectiveness_by_type.
     This closes the meta-learning loop: reflection quality → depth allocation → better reflections
     # ⛔ KNOWN AND OWNED: THE RATE IS STRUCTURALLY 1.0. DO NOT RE-DERIVE IT OR
     # FILE A GOAL FOR IT. The log's only producer (log_reflection_quality in
     # utilization-feedback.py) is handed helpful items only, so every row reads
     # helpful=true. Measured at fire #118 (zeta, 2026-09-30): 279 of 279
     # rows helpful, no `type` field, cap 500. So "the loop" above never closes:
     # no type can fall below 1.0. Owner: g-115-7398. Run the bookkeeping, and
     # attach a fresh count there instead of rediscovering this (rb-7613).
     # There is no type field, so the split is a prefix heuristic: ref-2026-* and
     # ref-hyp* are hypothesis rows; everything else is execution.
6. invoke /replay --sharp-wave --selective (if violations detected)
7. **Tree Health Lint (wiki integrity check)**:
     # Periodically verify the knowledge tree's structural and content health.
     # Inspired by Karpathy's wiki "health checks": find inconsistencies,
     # flag stale data, discover missing cross-references.
     # tree-lint.sh reads _tree.yaml once (never --summary, which lacks
     # retrieval_count: g-115-4110), counts stale high-retrieval nodes (rc>10,
     # >14d), appends the TOP 5 to knowledge_debt's FREE slots only (guard-7307),
     # and sets growth_state ready_to_decompose on nodes over K_max*2 children.
     # The measured warnings behind each rule are in its docstring.
     Bash: tree-lint.sh --apply
     # Exit 2 = _tree.yaml unreadable: no counts, never read it as zero stale.
     # A null free / k_max / wide, or a non-empty errors[], means that part did not run.
     Log: "▸ Tree lint: {stale} stale high-retrieval nodes (of {hi} with rc>10); flagged {flagged}, refreshed {refreshed}"
     # xref_candidates: entities naming 2+ nodes. entity_index has been empty
     # since 2026-08-16, so expect none: the sub-step is inert, not clean.
     FOR EACH candidate in xref_candidates:
         IF those nodes' .md files do not cross-reference each other:
             Add "See also: [{other_node}]({other_node.file})" to both nodes
             Log: "▸ Tree lint: cross-reference added between {node_a.key} and {node_b.key} (shared entity: {entity})"
     Report: "Tree lint: {len(flagged)} stale nodes flagged, {xref_count} cross-references added, {len(set)} wide nodes flagged"
