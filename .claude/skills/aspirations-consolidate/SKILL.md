---
name: aspirations-consolidate
description: "Runs session-end consolidation — the hippocampal sleep-replay pass that compresses session observations into long-term memory. Handles micro-hypothesis sweep, encoding queue processing, knowledge debt sweep, tree rebalancing, experience-to-skill mining, skill health check, aspiration archive, user recap, handoff writeout, and restart loop cycle. Use whenever the aspirations loop stops (any stop condition), before agent-state transitions to IDLE, or when the orchestrator hits an explicit consolidation checkpoint."
user-invocable: false
parent-skill: aspirations
triggers:
  - "Session-End Consolidation Pass"
conventions: [aspirations, pipeline, experience, journal, handoff-working-memory, session-state, tree-retrieval, goal-schemas, coordination]
minimum_mode: autonomous
companion_scripts: [core/scripts/encoding-select.sh]
revision_id: "skill-bootstrap-aspirations-consolidate-ad0fdd"
previous_revision_id: null
---

# Session-End Consolidation Pass

Run when the aspirations loop stops (any stop condition). This is the hippocampal "sleep replay" that compresses session observations into long-term memory. Covers micro-hypothesis sweep, encoding queue processing, dynamic consolidation budget, overflow queue management, encoding competition, tree encoding, knowledge debt sweep, snapshot invalidation, experience archive maintenance, journal logging, working memory archival, tree rebalancing, skill health report, aspiration archive sweep, user goal recap, continuation handoff, and restart loop cycle.

Note: Consolidation MUST NOT call session-state-set.sh.
Only /start and /stop may change agent-state.

Note: minimum_mode is `autonomous` but /stop's deferred sequence (Phase -1.4 in aspirations/SKILL.md)
invokes this AFTER setting state to IDLE (D1) and BEFORE setting mode to reader (D7).
The mode is still `autonomous` at invocation time (D4). If Phase -1.4 step ordering changes, this breaks.

## Parameters

- `stop_mode` (boolean, default: false) — When true, skip Steps 7 (skill gap review),
  7.5 (experience-to-skill mining), 8 (skill health report),
  8.7 (user goal recap), and 10 (restart).
  Used by /stop to run proper consolidation without restarting the loop.

- `goals_completed_this_session` (int) — close-EVENT count for the session,
  passed by `/aspirations` (its Session-End pass). The orchestrator derives it
  from `loop_state.goals_completed`, NOT from working memory.
- `session_count` (int), `evolutions_this_session` (int) — passed in the same
  call.

  These three were passed by the caller but UNDECLARED here until g-115-4935,
  and that gap is the root cause of the defect it fixes. Undeclared, Step 8.87
  reached for a working-memory field that merely SHARES THE NAME
  `goals_completed_this_session` — a top-level WM key (wm.py TOP_LEVEL_KEYS)
  holding a LIST, not this int. That read also lands AFTER Step 5's wm-reset,
  which returns the list to its `[]` template value because the only top-level
  field surviving reset is SESSION_IDENTITY_FIELDS = {"session_start"}. So the
  team-state field published a stale prior-session figure: measured 2026-08-04
  (alpha) at 125 where the true count was 270 — and 270 is exactly what
  `loop_state.goals_completed`, i.e. this parameter, already held.

  Prefer this parameter over any working-memory read for the session count.
  The two rejected alternatives, recorded so the choice is not silently
  re-litigated: adding the WM field to SESSION_IDENTITY_FIELDS would make it
  survive until `wm clear-identity` at /stop D4.5, so a session ending without
  a graceful stop leaks its count into the next one — reproducing the same
  stale-count symptom by another route. Recomputing from the world store via
  `completed_by` would change what the field MEANS (currently-completed goals
  rather than close events; measured 255 vs 270 on the same session, the gap
  being recurring-goal closes) and is a deliberate semantic change, not a bug
  fix.

---

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

```
# Consolidation — run before session exit

-1. GENERALIZE-DOWN BODY-WM MERGE (Phase 1C, g-306-63):
   # The reducer IS this consolidating session (it holds running-session-id) —
   # the EXISTING reducer the Mind/Body design merges into. Before triage reads
   # WM, merge back every non-reducer worker Body that closed since the last
   # consolidation: each carries body_state=closed-pending-merge (set by the
   # stop-hook producer on Body close). generalize_down delta-merges each Body's
   # forked WM into the reducer's WM under per-slot policies (arrays
   # append+content-hash-dedup; active_context/session-identity reducer-wins;
   # numeric counters SUM; ISO-timestamp cadence-trackers latest-wins; loop_state
   # recurses), copies back to the reducer WM, re-scans once for late arrivals,
   # and marks each manifest body_state=merged. Running it FIRST means merged Body data
   # (micro_hypotheses, encoding_queue, conclusions, ...) lands in the triage counts
   # below and gets consolidated THIS pass.
   #
   # DORMANT in single-runner (no closed-pending-merge manifest): a no-op. Direct
   # py -3 (NOT the .sh wrapper) per rb-225/rb-247 (Windows bash-subprocess hang).
   # FAIL-OPEN: a merge error must never block consolidation — log and proceed.
   # BUDGETED (g-115-15707): foreground, timeout 600000; 300 s for new staged units, then the batch in hand is finalized.
   Bash: py -3 core/scripts/body-merge.py generalize-down --agent "$MIND_AGENT" --output json --budget-seconds 300
   # Parse the JSON summary. IF merged or noop non-empty:
   #   Log "▸ GENERALIZE-DOWN: merged {len(merged)} Body(ies), {len(noop)} no-op,
   #        {len(skipped)} skipped (scanned {scanned})" (+ "; {staged_remaining} left" if > 0).
   # On a non-zero exit: Log the stderr line and CONTINUE to triage (fail-open).
   # KEEP `merged_goal_ids` from this summary — Step -0.9 consumes it, and this
   # is the ONLY moment it can be read. See that step for why.

-0.9. WORKER-GOAL RETROSPECTIVE (Phase B, g-306-198):
   # A WORKER Body executes goals but never runs the reducer-only close phases,
   # so a goal it completed reaches the shared store with `outcome_note` written
   # and every reducer lane (the script's `run_lanes`) simply ABSENT, with
   # nothing downstream to fill them. This step fills them.
   #
   # RUN IT NOW OR NOT AT ALL. `merged_goal_ids` names the completed goals that
   # arrived from a Body, and it is derivable ONLY here: the WM rows carry no
   # session id, `claimed_by`/`claimed_by_sid` are erased at close (0 of 4015
   # completed goals carry either — deliberate, g-115-3176), and
   # body-manifest.yaml records no goal list. Re-running generalize-down does
   # NOT recover them: the Bodies are already marked merged, so the second run
   # returns an empty list. If this step is skipped, those goals keep their
   # missing lanes permanently.
   IF the Step -1 summary's `merged_goal_ids` is empty:
       SKIP — no Body contributed a completed goal this merge (the dormant
       single-runner case, and the common one). Continue to triage.
   ELSE:
       Bash: py -3 core/scripts/worker_retrospective.py --agent "$MIND_AGENT" \
               --goal-ids "{comma-joined merged_goal_ids}" --apply --output json
       # (`--from-merge-summary <path|->` accepts the generalize-down JSON
       #  directly when a scripted caller has it on disk or on stdin.)
       # Idempotent: each goal is marked `retrospective_encoded` on its own
       # record once its lanes land, and a marked goal is never re-run. The
       # marker is deliberately WITHHELD when every lane failed, so a transient
       # store fault retries next pass instead of being recorded as done.
       # Parse the JSON. Log "▸ WORKER-RETROSPECTIVE: {planned} planned,
       #   {len(applied)} applied, {len(skipped)} skipped".
       # On a non-zero exit: log and CONTINUE to triage (fail-open — a
       # retrospective failure must never block consolidation).
   #
   # THE THREE LANES IT DOES NOT RUN ARE YOURS. The script calls every lane
   # writer taking a goal id; read `run_lanes` for the list, never a count here
   # (this one said "four" through two additions). It reports
   # `pending_judgment_lanes`
   # — verification, execution_feedback, user_notable — and does NOT fill them:
   # their writers exist but consume LLM RATINGS, and a script supplying its own
   # scores would fabricate the measurement the lane records (the same reason
   # state-update-audit SKIPS the imp@k snapshot on an unmeasured close rather
   # than writing a false 0.0, g-115-2441). For each applied goal, read its
   # `outcome_note` and decide those three yourself — post-hoc verification,
   # a spec-quality rating via `state-update-audit.sh execution-feedback`, and
   # whether the user would want to know.

0.1. CONSOLIDATION TRIAGE GATE:
   # One copy of the gate: core/scripts/consolidation-precheck.py, the same
   # script the orchestrator and /stop run before routing here. Step 0.1 used
   # to be duplicated in consolidation-precheck.py by hand (a full
   # working-memory read plus the whole unreflected-hypothesis array, counted
   # in context); the script now carries every count and rail below.
   # It counts: micro_hypotheses, encoding_queue, knowledge_debt, conclusions,
   # recent_violations, overflow-queue.yaml items, and REFLECTABLE unreflected
   # hypotheses (live+archive union, live wins, shared _reflectable filter —
   # parity with `pipeline-read.sh --unreflected` is MEASURED, g-115-6173).
   # Rails it applies: violations or overflow items count toward total
   # (→ full); prior_lean >= 3 from agents/<agent>/session/consolidation-lean-streak
   # (the source of truth, NOT handoff.yaml, which boot deletes) → full;
   # any script error → verdict FULL → full.
   triage = Bash: bash core/scripts/consolidation-precheck.sh
   prior_lean = triage.prior_lean or 0     # Step 9 writes prior_lean + 1 or 0
   IF triage.tier == "lean":
       consolidation_tier = "lean"
   ELSE:                                   # "full", missing, or unparseable output
       consolidation_tier = "full"
   IF triage.lean_ceiling_hit:
       Log: "▸ TRIAGE: OVERRIDE → full (ceiling: {prior_lean} consecutive lean sessions)"

   Log: "▸ TRIAGE: {consolidation_tier} (micro={triage.micro_hypotheses} enc={triage.encoding_queue} debt={triage.knowledge_debt} concl={triage.conclusions} unrefl={triage.unreflected} overflow={triage.overflow_queue} violations={triage.violations})"

# ── LEAN FAST PATH ─────────────────────────────────────────────────────
# When all data queues are verified empty, skip Steps 0–2.8 entirely.
# Step 2.9 (Experience Distillation) and mandatory steps (3+) still run.
IF consolidation_tier == "lean":
   Output: "▸ CONSOLIDATION: lean path — no session data to encode"
   # Experience archive still runs (timer-based sweep, not session-dependent)
   Bash: experience-archive.sh
   # JUMP → Step 2.9 (experience distillation — runs on both paths)

# ── FULL PATH ──────────────────────────────────────────────────────────
IF consolidation_tier == "full":

Bash: config-get.sh memory-pipeline consolidation.replay_priority_order

0. Micro-Hypothesis Sweep:
   Bash: wm-read.sh micro_hypotheses --json
   IF micro_hypotheses is non-empty:
     batch_micro_result = invoke /reflect --batch-micro
     # This computes batch stats, promotes surprises to encoding_queue,
     # updates pipeline micro_hypothesis_stats
     # and writes journal batch summary.
     # Promoted micro-surprises are now in encoding_queue for step 1.

     # Actionable work from batch patterns
     IF batch_micro_result.actionable_discoveries is non-empty:
       FOR EACH discovery in actionable_discoveries:
         Determine target aspiration as sq-013 step 2 (current → other active → /create-aspiration)
         Build goal: discovery_type "micro_batch", origin_signal "investigate:micro-batch-<tag>"
         File via aspirations-add-goal.sh --source {asp.source} <target-asp-id>
         Log: echo '{"event":"micro-batch-discovery","details":"{discovery_type}: {one-line discovery} -> {target-asp-id}"}' | bash core/scripts/evolution-log-append.sh || echo "rc=$?"

0.5. Unreflected Hypothesis Sweep:
   Bash: pipeline-read.sh --unreflected
   # g-115-6173: gate on the REFLECTABLE subset (outcome CONFIRMED/CORRECTED —
   # SSOT core/scripts/_reflectable.py), not array non-emptiness. The widened
   # array carries a permanent floor of structurally-unreflectable records
   # (UNRESOLVABLE/EXPIRED/no-outcome), so a bare existence check would invoke
   # the sweep on every full consolidation forever with nothing to reflect on.
   IF any record has outcome in {CONFIRMED, CORRECTED}:
     invoke /review-hypotheses --learn
     # This reflects on each unreflected hypothesis, sets reflected: true,
     # and pushes encoding items into encoding_queue for Step 1.
     Output: "▸ CONSOLIDATION: reflected on {count} unreflected hypotheses"

0.6. Source-Integrity Verifier (Gap-16 — never-summarize-summaries):
   # Invariant (GSD 2.0 / BRD Gap 16, guard-745): every summary level this
   # skill generates — journal batch summary (Step 0), handoff session_summary
   # (Step 9), team-state session summary (Step 8.87), tree-node summaries
   # (Step 1+) — MUST regenerate from the RAW level below (journal + actual
   # state), NEVER from a prior summary file. Summarizing a summary compounds
   # lossy re-compression across session boundaries (the summary-of-summary
   # degradation).
   #
   # The verifier fails LOUD (exit 1) when a source path is a summary artifact
   # (handoff.yaml, session-summary*, *-summary.*, paths under /summaries/);
   # raw sources (journal/, experience.jsonl, session state) pass (exit 0).
   journal_src="agents/<agent>/journal/{YYYY}/{MM}/{YYYY-MM-DD}.md"
   Bash: bash core/scripts/consolidate-source-verify.sh "$journal_src"
   IF exit 1:
       # A summary file was about to be consolidated AS a raw source — STOP.
       # Re-point the source at the raw journal/state before summarizing. This
       # is a fail-loud invariant (guard-745), not an advisory: do NOT proceed
       # to summarize from a summary.
       Output: "▸ CONSOLIDATION HALT (Gap-16): source '{journal_src}' is a summary artifact — re-point at raw journal+state before summarizing"
   # Apply the SAME check to any other path used as a summary-generation source
   # later in this skill (handoff session_summary inputs at Step 9, team-state
   # session summary inputs at Step 8.87): each such source MUST be raw.

0.65. Cluster-Then-Summarize the Session Journal (BRD Gap 1d, g-306-09):
   # Lyfe Agents cluster-then-summarize, applied to the session journal:
   # instead of ONE linear summary over all of today's journal entries, GROUP
   # entries by similarity FIRST, then write ONE summary per cluster. Per-cluster
   # summaries preserve the topical separation a single linear summary blurs, so
   # the downstream handoff key_outcomes (Step 9, boot-retrievable) stays
   # granular rather than mushy. This is the cheap half of the retrieval upgrade
   # (before Gap 1b/1c). FULL path only (lean/fast sessions have too few entries
   # for clustering to add value — this step lives inside `tier == "full"`).
   #
   # CLUSTERING METHOD = LEXICAL TOKEN-OVERLAP, NOT EMBEDDINGS (rb-1781 +
   # first-principles.md). The BRD framed this as "embedding similarity," but a
   # first-principles read of the premise rejects embeddings here:
   #   (a) No embedding infrastructure exists in this framework — the retrieval
   #       engine and goal_duplication.py both discriminate via IDF-weighted
   #       token-overlap, and building an embedding service is the inherited-
   #       solution anti-pattern g-305-05 already declined.
   #   (b) A single session's journal entries are a semantically-HOMOGENEOUS
   #       corpus (one agent, one session, shared framework vocabulary), exactly
   #       the shape where topical embeddings are a PRECISION TRAP (rb-1781:
   #       cosine>=0.7 fires between genuinely-different entries). Token-shape
   #       (which subsystem/file/mechanism an entry names) discriminates better.
   # The embedding->lexical decision is logged to pending-questions + the
   # decisions board for the BRD author to review (executed, override-if-disagree).
   The split and the grouping are a script; the summaries stay yours:
   Bash: journal-cluster.sh   # today's raw journal, entries since WM session_start
   # It groups by goal-id family (the aspiration prefix), then merges clusters that
   # share distinctive tokens (subsystem names, paths, mechanism words; framework
   # stopwords and tokens in most entries dropped), across aspirations too.
   # Journal entries carry no category, so that middle rule has no input here.
   # `linear: true` (< 4 entries) returns one "session" cluster: the linear summary.
   # Exit 2 (journal unreadable): one "session" cluster from the journal as read by hand.
   FOR EACH cluster: read only its entries (times listed) and write
     {label: cluster.label (keep or sharpen), summary: ONE compressed summary of those entries}
   Output: "▸ Journal cluster-summarize: {entries} entries -> {cluster_count} cluster(s): {[c.label for c in clusters]}"
   # Retrievability (verification outcome 2): stash the per-cluster summaries in a
   # WM slot. Step 9 reads this slot and makes each cluster.summary one
   # key_outcomes entry in the handoff, so the per-cluster summaries survive to
   # the next session (boot reads handoff.yaml) — they remain retrievable.
   # The slot crosses the Step-5 wm-reset boundary BY DESIGN: wm.py
   # RESET_SURVIVING_SLOTS exempts it (g-115-1992 — reset previously wiped it,
   # so Step 9 always read null on the full path and silently fell back to the
   # linear summary).
   Bash: echo '<json array of {label, summary} per cluster>' | bash core/scripts/wm-set.sh journal_cluster_summaries
   # Retrieval-not-degraded (verification outcome 3): every entry is still
   # represented, now under a topical label — per-cluster summaries are strictly
   # MORE granular than the prior single linear summary, so the next session can
   # target a cluster instead of scanning one blob. No information is dropped.

0.7. Operational Gotcha Sweep (safety net):
   # Catch error-then-fix patterns that Phase 6.5 missed (e.g., errors during
   # boot, consolidation itself, or non-goal work). Budget: max 2 new entries.
   #
   Read today's journal: agents/<agent>/journal/{YYYY}/{MM}/{YYYY-MM-DD}.md
   Scan for co-occurring patterns:
     (error|exception|traceback|failed|refused) AND (fixed|resolved|workaround|solution|root cause|turned out)
   
   IF potential gotcha patterns found (max 2):
       FOR EACH pattern:
           # Dedup against existing reasoning bank
           Bash: reasoning-bank-read.sh --summary
           IF not already encoded (no semantic overlap):
               Determine store: prescriptive → guardrail, diagnostic → reasoning bank
               Create entry via reasoning-bank-add.sh or guardrails-add.sh
                 applies_to: <any|framework|domain|specific>  # REQUIRED on rb-add.
                   # Ops gotchas about external services / domain infra → domain
                   # (this agent's deployment-specific services, products, integrations).
                   # Framework-internal gotchas (skill protocols, gates, hooks) → framework.
                   # Cross-cutting methodological gotchas → any.
                   # Single-incident with no transferable shape → specific.
                 tags: ["ops-gotcha", "consolidation-sweep"]
               Log: "CONSOLIDATION GOTCHA: {title} — encoded from session journal"
   Output: "▸ CONSOLIDATION: gotcha sweep — {N} new entries encoded"

1. Bash: bash core/scripts/encoding-select.sh select --new-domains <categories first touched this session> --write-overflow
   # Returns {budget, budget_inputs, selected, deferred, dropped, overflow_after, overflow_written, failures}.
   # Step 2 encodes `selected` in the order given; nothing else from the queue encodes this session.
   IF failures non-empty: Log "▸ CONSOLIDATION: encoding-select failures {failures}" and encode `selected` anyway
       (the overflow queue was not rewritten, so nothing deferred is lost).
```

### Dynamic Consolidation Budget, Overflow Queue Management and Encoding Competition

`encoding-select.sh select` owns these rules; the numbers come from
`core/config/memory-pipeline.yaml` (`consolidation_budget`,
`consolidation.replay_priority_order`), so this section does not restate them.

- **Budget:** min(max, max(min, base + violations x weight + new domains x
  weight + surprise-over-7 count)). Violations default to the
  `recent_violations` slot, surprise to queue items over 0.7; pass the
  new-domain count, which only you can judge.
- **Overflow queue** (`agents/<agent>/session/overflow-queue.yaml`). IF file does not exist: the queue is empty and
  selection goes on. An item whose observation matches a queue item is
  re-encountered: +0.15 and merged into that item. Otherwise three deferrals
  decay it x0.8, and under 0.25 it is dropped. The rewritten queue keeps at
  most 20 items.
- **Competition:** queue items plus overflow items at or above the 0.40
  encode floor, ranked by replay priority (violations first, context gap
  corrections next: hypotheses where /reflect Step 7.7 found missed context),
  then score. The budget is the ceiling and 0.40 the floor; what loses returns
  to the overflow queue and competes again next session.

```
2. For each item in `selected` (step 1):
   a. Determine target leaf node:
      # Legacy: standard_tier_deferred items may exist from previous sessions.
      # All items now use the same target resolution path.
      IF item.target_node_key:
          node = {key: item.target_node_key, file: item.target_node_file}
          verify = bash core/scripts/tree-read.sh --node {item.target_node_key}
          IF verify is empty:
              node=$(bash core/scripts/tree-find-node.sh --text "{item.observation}" --leaf-only --top 1)
      ELSE:
          node=$(bash core/scripts/tree-find-node.sh --text "{item.target_article}" --leaf-only --top 1)
      # Returns: {key, score, file, depth, summary, node_type}
   b. EXTRACT PRECISION from encoding queue item:
      IF item has precision_manifest AND it is non-empty:
          precision_data = item.precision_manifest
      ELIF item has source_experience:
          Bash: experience-read.sh --id {item.source_experience}
          Read content .md for full-fidelity context; extract precision items
      ELSE:
          Scan observation text for exact values; build precision manifest
      See core/config/conventions/precision-encoding.md for schema and extraction heuristics.
   c. IF precision_data non-empty:
        echo '<precision_data>' | Bash: precision-values-append.sh --node-path {node}
   d. Append compressed narrative (1-3 sentences) to "Key Takeaways" section
   d.5. IF encoding item contains a behavioral rule (IF X THEN Y pattern):
        Append to "## Decision Rules" section (create if missing).
        Format: `- IF {observable condition} THEN {specific action} — source: {item.source_goal}`
        Same criteria as state-update Step 8e: concrete, testable, actionable, no duplicates.
   e. PRECISION AUDIT: step c re-reads the node; its exit 1 means fix it first
   # T21 PostToolUse hook (`tree-front-matter-sync.py`) atomically bumps
   # _tree.yaml last_updated on every Edit of a tree node .md — no
   # explicit `tree-update.sh --set last_updated` call needed here.
   f. If leaf node changed significantly:
      - Update the node via batch:
        echo '{"operations": [
          {"op": "set", "key": "<node.key>", "field": "confidence", "value": <new-value>},
          {"op": "set", "key": "<node.key>", "field": "capability_level", "value": "<new-value>"}
        ]}' | bash core/scripts/tree-update.sh --batch
      - Propagate changes up parent chain:
        bash core/scripts/capability-propagate.sh <node.key>
        # runs tree-propagate.sh, then logs each capability RISE as a capability_unlock
        IF capability_changes is non-empty:
          For each changed ancestor: Read ancestor.file (.md)
          Append 1-sentence compressed summary of the new insight to "Key Insights" section
          Set last_update_trigger: {type: "consolidation", source: "session-end encoding", session: N}
          Update .md body text (capability map table)
        If root-level domain summary changed:
          bash core/scripts/tree-update.sh --set root summary "<updated>"
        - Update agents/<agent>/developmental-stage.yaml highest_capability if exceeded

   # Legacy: apply metadata updates for items that have them (e.g., from previous sessions)
   IF item.metadata_updates:
       echo '{"operations": [
         {"op": "set", "key": "<node.key>", "field": "confidence", "value": <item.metadata_updates.confidence>},
         {"op": "set", "key": "<node.key>", "field": "capability_level", "value": "<item.metadata_updates.capability_level>"}
       ]}' | bash core/scripts/tree-update.sh --batch
       # Growth triggers
       Bash: tree-growth-check.sh <node.key> --apply   # structural decompose, then split
       IF action == "maintain": Invoke /tree maintain
       # Capability event logging
       IF item.metadata_updates.capability_level crosses threshold:
           Log capability event: echo '{"event":"capability_unlock","details":"{node.key} upgraded from {old_level} to {new_level}"}' | bash core/scripts/evolution-log-append.sh || echo "rc=$?"
           Update agents/<agent>/developmental-stage.yaml highest_capability if exceeded

2.25. Knowledge Debt Sweep (digest Section E is the SSOT):
   Bash: knowledge-debt-sweep.sh plan     # normalized, HIGH first then oldest; each row has key + lane
   FOR EACH row:
       lane attribution → debt-attribution.sh on the node (Section E step 1); resolved → note row.key
       lane inline      → reconcile now: read the node, actually retry the data acquisition
                          (try the infrastructure, never assume it is still down); on success update
                          the node with trigger {type: "debt-reconciliation", source: debt.source_goal},
                          propagate if significant, note row.key
       lane routed-goal / carry → nothing (apply resolves / ages them)
   Bash: knowledge-debt-sweep.sh apply --resolved <noted keys, comma-separated>
   # Resolves routed-goal rows, ages the rest, drops at the ceiling (diary line first,
   # Investigate for HIGH), dedups by node_key and writes back with the CAS token.
   Report: "Knowledge debts: {resolved_auto + resolved_by_model} resolved, {carried} carried forward, {dropped} dropped"

<!-- Steps 2.6-10 are mirrored in core/config/consolidation-housekeeping.md (fast-path digest) -->
<!-- If editing steps below, update that file to match. Sync date: 2026-04-04 -->

2.6. Experience Archive Maintenance + Encoding Weight Adjustment:
   # Sweep stale experiences to archive
   Bash: experience-archive.sh

   # Encoding weight adjustment: RETIRED until experience records carry the
   # weights they were encoded with (none do: experience.py DEFAULT_FIELDS), and
   # utility_ratio reads times_useful, never written (g-115-6898). Report `retired`.

2.7. Conclusion Quality Sweep:
   tally = Bash: conclusion-audit.sh stats   # total, negative, correct, wrong, pending, avg_signals, wrong_conclusions
   IF tally.total > 0:
       # Extract lessons from wrong conclusions — encode INLINE (not queued,
       # because the main encoding loop in Step 2 has already finished and
       # wm-reset in Step 5 would discard queued items).
       FOR EACH conclusion IN tally.wrong_conclusions:
           IF not already captured as guardrail or reasoning bank entry:
               Log: "JUDGMENT LESSON: concluded '{conclusion.conclusion}' but was wrong — {conclusion.outcome_source}"
               # Encode directly to tree: the node registered for the conclusion's category, append to Key Insights
               found=$(bash core/scripts/category-resolve.sh --label "{conclusion category}")
               IF found.answer == "node":   # else the Log line above is the record: never text-match the label
                   Append to Key Insights in found.file: "Judgment correction: {conclusion.conclusion} was wrong — {outcome_source}"
                   # T21 hook auto-bumps last_updated on the Append above.
       Log summary: "Judgment quality: {tally.total} conclusions ({tally.negative} negative), {tally.correct} correct, {tally.wrong} wrong, {tally.pending} pending. Avg signals: {tally.avg_signals:.1f}"

2.8. Pending Questions Re-evaluation:
   Bash: pending-questions-read.sh --status pending   # JSON array; goal-backed and legacy entries alike
   IF the array has entries:
       FOR EACH pending question:
           # Re-evaluate: can the agent now answer this itself?
           # Check knowledge tree, experience archive, and session learnings.
           node=$(bash core/scripts/tree-find-node.sh --text "{question.question}" --leaf-only --top 3)
           IF relevant knowledge found that answers the question:
               Bash: pending-questions-close.sh --agent {agent} --id {question.id} --answered-by {agent} --rationale "Self-resolved: {one-line answer from knowledge}"
               Log: "PENDING QUESTION RESOLVED: {question.id} — answered from accumulated knowledge"
           ELIF question is still relevant but unanswerable:
               # Keep pending — it genuinely needs user input
               pass
           ELIF question references infrastructure/state that has changed:
               Bash: pending-questions-close.sh --agent {agent} --id {question.id} --answered-by {agent} --rationale "Stale: conditions changed since question was created"
               Log: "PENDING QUESTION STALE: {question.id} — conditions changed"
       Report: "Pending questions: {resolved_count} self-resolved, {stale_count} stale, {remaining_count} still pending"

# ── END FULL PATH (Steps 0–2.8 above only run when consolidation_tier == "full") ───

# ── ALWAYS-RUN STEPS (both full and lean paths) ──────────────────────

2.9. Experience Distillation (compile experiences into tree wiki):
   # Reads from experience archive, NOT WM queues — runs on both full and lean paths.
   # Experiences are raw data. The tree is the compiled wiki.
   Bash: experience-clusters.sh
   # Groups the 30 most recent goal_execution records by tree_nodes_related:
   # prints the 5 largest nodes with 3+ records, each record's content_path,
   # and the deferred and below-threshold counts.
   FOR EACH printed node:
     # Read the FULL experience content files (not just JSONL summaries)
     FOR EACH printed record of that node:
       Read {content_path}
       Extract: verbatim_anchors, key findings, exact values, failure sequences
     
     # Synthesize into deep tree content (NOT 1-3 sentence compression)
     Read the target tree node .md file
     Compose a multi-paragraph synthesis that:
       - Preserves specific technical detail (exact error messages, thresholds, sequences)
       - Identifies patterns across experiences (what worked, what failed, why)
       - Extracts decision rules with concrete conditions
       - Notes contradictions or evolution in understanding over time
     
     Edit target node .md with synthesized content
     Update node metadata via batch:
       echo '{"operations": [
         {"op": "set", "key": "<node-key>", "field": "last_updated", "value": "<today>"},
         {"op": "increment", "key": "<node-key>", "field": "article_count"}
       ]}' | bash core/scripts/tree-update.sh --batch
     Set last_update_trigger: {type: "experience-distillation", session: N}
     Check growth triggers (same as Step 2 growth trigger block):
       Decompose is STRUCTURAL, not line-count (g-306-13; board msg-20260619-075228-bravo-086).
       Do NOT compute a line count and do NOT set growth_state ready_to_decompose:
       tree.py get_decompose_candidates selects on leaves-under-node >
       K_max^(D_retrieval-1) and never reads decompose_threshold, so a line-count
       flag is INERT — it writes a field no reader acts on. Ask the tool instead:
         bash core/scripts/tree-read.sh --decompose-candidates
         If the node is listed: Invoke /tree maintain
     Log: "EXPERIENCE DISTILLATION: {node_key} enriched from {count} experiences"
   
   Report: "Experience distillation: {distilled_count} nodes enriched, {printed below count} clusters below threshold"

3. **MANDATORY** — run even if all earlier steps had empty data:
   Bash: consolidation-journal.sh --tier {consolidation_tier} --reason "{reason summary}" [--encoded N --discarded N --flagged N] [--articles key1,key2]
   # Writes the "## Consolidation" entry and Step 4's archive from one WM read.
   # Full path: pass Steps 1-2's counts and the nodes Steps 1-2.9 updated (one
   # left out prints n/a). Exit 2 (WM unreadable, nothing written) or 3: log, go on.

4. **MANDATORY** — the Step 3 call, BEFORE wm-reset (Step 5). Its stdout `carry`
   is the Step 4 read later steps use (`counted_goals_this_session`, `known_blockers`).

   Do NOT source the session goal count from this read (g-115-4935). It
   arrives as the `goals_completed_this_session` PARAMETER — see ## Parameters
   — which is immune to the reset below. Step 8.87 and Step 9.7 both use that
   parameter.
5. Bash: wm-reset.sh
   # journal_cluster_summaries survives this reset (wm.py RESET_SURVIVING_SLOTS,
   # g-115-1992) — Step 9 consumes it one-shot and clears it.

5.5. Presence file truncation (g-115-411 — cross-agent presence): keep the
   last 1000 entries of each `world/presence/<agent>.jsonl` under the store
   lock. Does nothing when there are no presence files. A WARN line names any
   file left unbounded, and the exit code is 1. Do NOT add `2>/dev/null` or
   `|| true`: this step once ran for months without truncating anything because
   its failure looked like success (g-115-5023; history in the script).

   Bash: bash core/scripts/presence-truncate.sh

6. Tree Rebalancing — runs always, including stop_mode. Symmetric with the
   FAST consolidation path in `core/config/consolidation-housekeeping.md`
   Step 6: both invoke `/tree maintain --stop-mode` (small caps from
   `core/config/tree.yaml` `stop_mode_caps`) under stop_mode=true so /stop
   stays fast. Skipping this step in any context is a guardrail violation.

   # g-115-5421: debt = ACTIONABLE total (bare low_utility excluded — the
   # over-flag class that armed this predicate permanently).
   debt_json=$(bash core/scripts/tree-read.sh --debt)
   debt_count = debt_json.total
   debt_threshold = debt_json.threshold   # default 40

   IF stop_mode == true:
     Invoke /tree maintain --stop-mode   # small caps (stop_mode_caps), fast /stop
   ELIF debt_count > debt_threshold * 3:
     Invoke /tree maintain --backlog     # elevated caps, largest-first
   ELSE:
     Invoke /tree maintain                # standard caps

   All three paths run all 8 ops: DECOMPOSE, REDISTRIBUTE, DISTILL, SPLIT, SPROUT, MERGE, PRUNE, RETIRE.
   DECOMPOSE grows tree depth, DISTILL concentrates low-utility nodes, RETIRE removes dead ones.
   Report any structural changes to journal

7. Skill Gap Review (skip in stop_mode):
   IF stop_mode != true:
     Bash: forge-gate-check.sh --all   # rc 2: gate could not run
     Report its counts and BLOCK reasons; each PASS/WAIVED line is
     ready for "/forge-skill skill <gap-id>"
     # Disposition sweep (g-378-18129): high-value gate-passing gaps with no open
     # forge goal and no disposition must be surfaced. Rule: skill-gaps.yaml
     # `disposition_sweep`; WHY: rationale/forge-gap-disposition-sweep.md.
     Bash: skill-gap-disposition-sweep.sh   # rc 1 = undecided remain (WARN); rc 2 = skip

7.5. Experience-to-Skill Mining (skip in stop_mode):
   IF stop_mode != true:
     # Mine experience records for repeated procedures
     Bash: experience-read.sh --type goal_execution --recent 30
     Read core/config/skill-gaps.yaml (experience_mining config)

     Group experience records by category + skill.
     FOR EACH cluster of 3+ successful executions sharing procedural patterns:
       Bash: echo '{"find":"<common procedure>"}' | bash core/scripts/skill-gap-record.sh
       IF no match covers this procedure:
         Bash: echo '{"procedure_name":"<common procedure>","estimated_value":"medium","type":"<utility|analytical>","source":"experience-mining","times_encountered":<cluster_size>,"evidence_experiences":[<experience ids>],"encounter":{"date":"<YYYY-MM-DD>","context":"experience mining: <cluster_size> executions in <category>"},"reason":"experience-mining"}' | bash core/scripts/skill-gap-record.sh
         # `type` is REQUIRED (g-115-3131): utility = an ALREADY-DERIVED procedure
         # (deterministic steps) -> CALIBRATE; analytical = the OUTPUT needs
         # domain-mature judgment -> EXPLOIT. Unsure -> `utility`.
         Log: "EXPERIENCE MINING: registered gap {gap_id} from {cluster_size} similar executions in {category}"
       ELIF existing gap covers this AND gap.source != "experience-mining":
         Bash: echo '{"gap_id":"<gap-NNN>","by":<cluster_size - 1>,"encounter":{"date":"<YYYY-MM-DD>","context":"experience mining: <cluster_size> executions in <category>"},"reason":"experience-mining"}' | bash core/scripts/skill-gap-record.sh
         Log: "EXPERIENCE MINING: strengthened existing gap {gap.id} with {cluster_size} experience records"
     # skill-gap-record.sh is the one gap writer: next id, the write, the read-back.
     # On verdict `unconfirmed` do NOT write again (guard-1578).
     # Cap: max 3 new gaps per mining pass (experience_mining.max_gaps_per_scan)
     Report: "Experience mining: {N} categories scanned, {M} new gaps registered, {K} gaps strengthened"

8. Skill Health Report (skip in stop_mode):
   IF stop_mode != true:
     Read .claude/skills/_tree.yaml
     # Skill-quality pipeline staleness guard (skill-telemetry-signal-master-plan
     # Layer 3). Catches Step 8.76 sampling-bias silences within 7 days instead
     # of the 25 days it took during the 2026-04-16 → 2026-05-12 silence.
     # With --file-goal, files an Investigate goal automatically when stale so
     # the next iteration probes it. Exit code 0=fresh, 2=stale (goal filed),
     # 3=missing file. Knowledge tree node:
     # skill-telemetry-signal-master-plan
     Bash: skill-quality-staleness-check.sh --file-goal --json
     # Quality-enriched report using skill analytics
     Bash: skill-evaluate.sh report
     Bash: skill-relations.sh discover
     Bash: skill-analytics.sh recommendations
     Report:
       Active skills: {count} (core: {N}, forged: {N})
       Gaps registered: {N} (ready to forge: {N})
       Skills forged this session: {list}
       Skills underperforming: {list from skill-evaluate report}
       Quality summary: avg={avg_overall}, min={min_overall}
       Relation discoveries: {proposed new relations from co-invocation patterns}
       Recommendations: {forge/retire/improve suggestions}
       Skill-quality pipeline: {fresh|stale (Investigate goal filed)|missing} from staleness-check JSON

8.5. Aspiration Archive Sweep:
   Bash: aspirations-archive.sh  (sweep completed/retired aspirations to archive)

8.6. Curriculum Gate Evaluation (as precheck 0.5i):
   Bash: bash core/scripts/curriculum-evaluate.sh   (read-only)
   invoke /curriculum-gates ONLY IF all_passed:true AND next_stage non-null
   # Else skip it (error, unconfigured, terminal, gates failing).
   # Include curriculum_stage in handoff.yaml (Step 9):
   #   curriculum_stage: {current_stage}
   #   curriculum_gates_passed: {N}/{total}  (N = gates passed)

8.65. **Meta-Strategy Session Review**:
   Bash: meta-session-impk.sh --since <`wm-read.sh session_start`> --goal-ids <loop_state.counted_goals_this_session from the Step 4 read, comma-joined>
   # One line: the mean learning_value of the velocity entries dated since session_start
   # (which survives the Step 5 reset) and, with --goal-ids, of those goals (a shared
   # store holds other Bodies' closes); the stored overall_imp_k over sessions_evaluated;
   # the delta (UP/DOWN past 0.1, else flat); and the three values to write, the overall
   # being the cumulative mean over sessions. Omit --goal-ids if Step 4 held none.
   Log the line. Write ONLY on status ok; "nothing to record" (absent, or no entries)
   writes nothing, since an empty session would drag the mean down:
   Bash: meta-set.sh meta.yaml overall_imp_k <printed value>
   Bash: meta-set.sh meta.yaml last_session_imp_k <printed value>
   Bash: meta-set.sh meta.yaml sessions_evaluated <printed value>

8.7. User Goal Recap (skip in stop_mode):
   IF stop_mode != true:
     Bash: open-user-goals.sh
     (open goals with "user" in participants, from the LIVE store; the compact summary is
      bounded and hides most of them, g-115-13848. First line = the count N)

     IF N > 0:
       Output visible recap:
       "═══ USER ACTION ITEMS ══════════════════════
       {N} goals waiting for your input:
       {for each goal}
       - {goal.id}: {goal.title}
         {goal.description (first line)}
       ═══════════════════════════════════════════════"

     Store user goal count for handoff (step 9)

8.87. Team State Session Summary:
   # Update shared team state with session-end summary
   goals_this_session = the `goals_completed_this_session` PARAMETER (g-115-4935).
   # Do NOT read it from working memory here. The WM key of the SAME NAME is a
   # different object (a list, not this int) and Step 5's wm-reset has already
   # returned it to `[]`, so a read here publishes an empty or stale count to
   # every partner that reads team-state. See ## Parameters for the measurement
   # and for the two rejected alternatives.
   # NOT affected by the same reset, verified 2026-08-10: `current_focus` below
   # is the literal "session ended", and `blocked_data` comes from the live
   # `goal-selector.sh blocked` call — neither reads working memory. Step 9's
   # handoff reads `journal_cluster_summaries`, which survives reset by design
   # (wm.py RESET_SURVIVING_SLOTS), so it is unaffected too.

   # Gather blocked data for critical path (used by both Step 8.87 and Step 9)
   # and publish the row: one command. It writes NESTED LEAVES only, never the
   # bare row path (guard-2769, g-115-5079: a whole-row value REPLACES the row and
   # once destroyed `beliefs` and `last_fresh_eyes_run`): last_active,
   # current_focus "session ended", session_goals_completed. It reads the row
   # before and after (the MANDATORY re-read; the write itself never tells you,
   # guard-2305), runs goal-selector.sh blocked, and updates critical_blockers
   # with the top 3 bottlenecks (goal_id, title, cause, downstream_count,
   # updated_by, updated_at) when there are any.
   Bash: bash core/scripts/team-state-session-end.sh --goals {goals_this_session}
   blocked_data = its `blocked` (Step 9 reads it)
   IF exit 1 AND `lost` is non-empty:
       # The pre-write copy-on-write snapshot in world/.history is the recovery
       # layer. Use DIFF, not restore -- restore is in-place and would clobber
       # what this step just wrote.
       Bash: bash core/scripts/history-list.sh "world/team-state/agents/<AGENT_NAME>.yaml"
       Bash: bash core/scripts/history-diff.sh "world/team-state/agents/<AGENT_NAME>.yaml" "<version-name>"
       Re-set ONLY the lost leaves (team-state-update.sh --field agent_status.<AGENT_NAME>.<leaf>), then re-read.
   Output: "▸ Team state: updated agent status (session ended, {goals_this_session} goals; lost: {lost or none}; critical blockers: {critical_blockers or 0})"

8.9. Release Held Claims (BOTH queues):
   # Prevent stale claims when session ends normally. See coordination convention.
   # Status filter excludes terminal-status goals — claim-clearing on completion
   # is enforced in cmd_complete_by/cmd_update_goal; this filter is defense in
   # depth so any future writer regression can't flood the release loop.
   #
   # Releases claims in BOTH queues and threads --source through every release
   # (g-306-258). WHY: core/config/rationale/consolidate-release-held-claims.md § Both queues
   # ── FOREIGN-SID GUARD (g-306-194) ─────────────────────────────────────────
   # Release ONLY claims held by THIS session: a worker Body can run as the same
   # agent name against the same queues. WHY: core/config/rationale/consolidate-release-held-claims.md § Foreign-SID guard
   #
   # THE GUARD IS `== MY SID`, NEVER `!= running-session-id` (running-session-id is
   # box-local). Skip every not-mine claim; stranded-claim-sweep.py owns the
   # foreign-SID decision. Do NOT "improve" this into a liveness test here; that
   # would be a second, competing foreign-SID policy.
   # WHY: core/config/rationale/consolidate-release-held-claims.md § Why == my SID
   #
   # A SECOND READ IS REQUIRED: aspirations-query.sh omits claimed_by and
   # claimed_by_sid, so read the active aggregate once per SOURCE.
   # WHY: core/config/rationale/consolidate-release-held-claims.md § Second read
   Bash: MIND_AGENT={agent} aspirations-query.sh --goal-field claimed_by {agent_name} --goal-status pending,in-progress,blocked
   FOR EACH distinct source among the returned rows:
       Bash: aspirations-read.sh --source <source> --active
       → sid_map[goal.id] = goal.claimed_by_sid   # for goals with claimed_by == {agent_name}
   FOR EACH returned goal:                      # NOT `WHERE source == "world"`
       held_sid = sid_map.get(goal.goal_id)
       IF held_sid AND held_sid != $MIND_SID:
           Log: "Skipped {goal.goal_id} — held by session {held_sid[:8]}, not this one ({MIND_SID[:8]})"
           continue
       # A NULL held_sid falls through to release DELIBERATELY: claims predating
       # g-115-3176 carry no sid, and preserving their pre-existing behaviour is
       # the same legacy rule _read_goal_claim_fields applies.
       Bash: aspirations-release.sh <goal-id> --source {goal.source}
       Log: "Released claim on {goal.id} ({goal.source} queue)"
       # ── PAIRABLE RELEASE POST (g-306-194, guard-1610) ─────────────────────
       # WORLD ONLY, mirroring _announce_release's own scope decision: an
       # agent-source queue is private, so a post about one is pure noise on the
       # shared channel. The RELEASE above still covers BOTH queues (g-306-258) —
       # announce scope and release scope deliberately differ, do not unify them.
       IF goal.source == "world":
           echo "RELEASING {goal.goal_id} -- returned to the world queue as pending because the session holding it ({MIND_SID[:8]}) is ending. Any agent may claim it now." \
             | Bash: board-post.sh --channel coordination --type release --tags "{goal.goal_id},{agent_name}"
   # The type, the tags and the "RELEASING <id>" prefix are each independently
   # load-bearing and are bound to the REAL consumer by
   # core/scripts/tests/test_release_announce_pairing.py.
   # Change any one of them and that test goes red.
   # WHY: core/config/rationale/consolidate-release-held-claims.md § Per-goal release post

9. Write Continuation Handoff:
   # Tier 0 phase-cost telemetry (plan: ~/.claude/plans/i-had-one-agent-luminous-reddy.md).
   # TWO-STEP under Windows bash. Previous single-pipeline (`script | py -c ... || echo`)
   # silently fell through to the `||` fallback under autocompact pressure, so alpha's
   # handoff showed "skipped (no markers)" despite 773 captured markers. Path via agent_dir() — g-115-9954; WHY: core/config/rationale/phase-cost-handoff-path.md
   Bash: source core/scripts/_paths.sh && LPC="$(agent_dir "$MIND_AGENT")/session/last-phase-cost.json" && { bash core/scripts/phase-cost-report.sh --write-report > "$LPC" 2>/dev/null || echo '{}' > "$LPC"; }
   Bash: source core/scripts/_paths.sh && LPC="$(agent_dir "$MIND_AGENT")/session/last-phase-cost.json" py -3 -c "import json,os; p=os.environ['LPC']; d=json.load(open(p)) if os.path.exists(p) and os.path.getsize(p)>2 else {}; print(d.get('written_to') or 'none'); print(d.get('summary') or 'skipped (no markers)')"
   → capture first line as phase_cost_report_path, second line as phase_cost_summary
   Bash: goal-selector.sh → get top-ranked goal for next session
   Read decisions_locked from current session context (if any)
   ### Scripted Handoff Build

   The LLM assembles a payload JSON with the prose fields (next_focus,
   reasons, `session_summary.key_outcomes`, decisions_locked) plus the structured fields
   already gathered above (phase_cost_report, goal-selector output,
   blockers, debts, user_goals), then pipes it to `handoff-yaml-build.sh`
   which validates required fields, defaults optionals, and writes the
   handoff.yaml atomically via `locked_write_yaml`.

   `key_outcomes` sourcing (BRD Gap 1d, g-306-09): read the
   `journal_cluster_summaries` WM slot written by Step 0.65. The slot survives
   Step 5's wm-reset by design (wm.py RESET_SURVIVING_SLOTS, g-115-1992), so a
   null read here means Step 0.65 genuinely didn't run — not the reset wiping
   it. Each cluster's `summary` becomes one `key_outcomes` entry (prefixed with
   its `label`), so the handoff carries the PER-CLUSTER journal summaries —
   topical and granular — rather than one linear blob. IF the slot is
   null/empty (lean session — the lean fast path skips Step 0.65; on the full
   path even a < 4-entry session writes a single "session" cluster), fall back
   to the prior single linear key_outcomes list. Clear the slot after reading
   (one-shot; next session's Step 0.65 re-populates it).

   **FIELD PATH — write it NESTED, at `session_summary.key_outcomes` (g-115-3385).**
   NOT top-level `key_outcomes`. Three sources agree the nested path is canonical:
   the schema example in `core/config/conventions/handoff-working-memory.md`, the
   only consumer (`boot/SKILL.md` auto-continuation status line, which renders
   `{session_summary.key_outcomes}`), and the "prior single linear key_outcomes
   list" named in the fallback above — that prior list was already the nested one,
   so the cluster summaries REPLACE its contents rather than creating a new
   top-level field. `handoff-yaml-build.py::_assemble()` is a fixed 17-key
   allowlist that carries `session_summary` through WHOLE but has no top-level
   `key_outcomes` slot, so a top-level emission is silently discarded: it
   validates cleanly, writes 17 fields, reports `flags: []`, and the per-cluster
   summaries never reach the next session. That is not hypothetical — it happened
   on the 2026-07-26 consolidation. The builder now reports any unrecognized
   top-level key in `dropped_keys` plus a stderr WARN, so a repeat is loud rather
   than silent, but the correct emission is nested in the first place.

   Required payload fields (all others optional — script defaults them):
   `session_number`, `next_focus`, `first_action.goal_id`,
   `first_action.reason`, `session_summary.goals_completed`,
   `session_summary.goals_failed`,
   `consolidation_meta.triage_tier` (the `consolidation_tier` value from
   the triage block at Step 0.1 — `"lean"` or `"full"`),
   `consolidation_meta.consecutive_lean_sessions` (the NEW streak count:
   `prior_lean + 1` when triage_tier is lean, `0` when full — same value
   written to `agents/<agent>/session/consolidation-lean-streak` below).
   Without these two, handoff.yaml's `consolidation_meta` defaults to
   `{}`, which reads as "nothing happened" even when Phase 8 inline-
   encoded a full session's worth of work — boot's status line at
   `boot/SKILL.md:226` then silently omits the "Last consolidation"
   row, losing the signal.

   Decision-classification convention (LLM responsibility when composing
   `decisions_locked`):
   - `kind: "strategy"` for approach / priority / sequencing decisions
   - `kind: "world_claim"` for infrastructure / availability / external
     state conclusions; also set `evidence_strength` to `weak|moderate|strong`
     (single error or single probe = weak)
   - Carry forward unexpired entries from the previous handoff; expire
     entries where `current_session - made_session > 3`

   `critical_path` is never composed (g-115-3361): `Bash: handoff-critical-path.sh`
   and put its JSON in the payload as printed. It reads `goal-selector.sh blocked`
   (roots ranked by downstream_count) and quotes each root's cause from its own
   record: defer_reason; blocker_ref.why, or type:external_id (both blocker_ref
   shapes); blocked_by; blocked_since. It prints `{}` only when the selector counts
   0 blocked goals, the value /boot Step 0.5 4c reads as an all-clear. Exit 2
   (selector unreadable): pass `critical_path: {"error": "<its error>"}`, never `{}`.

   ```
   Bash: echo '<payload>' | bash core/scripts/handoff-yaml-build.sh
   Read JSON: summary + written_path for confirmation.
   ```
   # Update the streak file (source of truth for anti-suppression ceiling)
   Write agents/<agent>/session/consolidation-lean-streak:
     IF consolidation_tier == "lean": prior_lean + 1
     IF consolidation_tier == "full": 0

9.5. Transfer profile: retired. No script or skill reads `meta/transfer-profile.yaml`
   (`meta-transfer.sh export` builds its bundle from the strategy files).

9.7. **Notify the User About Session End** (stop_mode ONLY):

   IF stop_mode != true: SKIP (mid-loop consolidations recur every few
   iterations; mid-session progress reporting belongs to
   /agent-completion-report Phase 5.5, not here.)

   ELSE (session is actually ending — /stop or productivity-stop-gate):
     # Rationale (WHY the agent decides, and why the subject must carry an
     # identity): core/config/rationale/session-end-notice.md

     THE AGENT'S OWN ACT, NOT A FRAMEWORK EMISSION (owner directive 2026-09-10).
     DECIDE, don't emit: read what he has already been told
     (`notification-outreach-gate.sh list --since-hours 24 --json`) and if a
     digest already carried this session and you add nothing, DECLINE — record
     `declined (already covered)`, say why in the journal. Declining is an
     outcome, not a skipped step. Owner's knob — RUN it, never assume:
     `bash core/scripts/session-end-notice-mode.sh` → auto|always|never
     (`never` = record `skipped (disabled)`, send nothing).

     Then notify the user about the session end.
     (Check `world/forged-skills.yaml` for a skill whose triggers match
     "notify the user" and invoke it with:
     - subject: "<agent> session <session_number> ended — <goals_completed_this_session parameter> goals closed"
       # The PARAMETER, not a working-memory read (g-115-4935) — same post-reset
       # staleness as Step 8.87, and the most user-visible instance of it.
       # AGENT + SESSION ARE LOAD-BEARING: without them the outreach gate reads
       # every agent's shutdown as ONE topic for 168h, so the first to stop mutes
       # the rest. Subject TEXT, never a "[Agent]" prefix (strip_agent_prefix
       # deletes those). Pinned by test_session_end_subject_identity.py.
     - message: a concise wrap-up — goals completed, aspirations
       completed/archived, tree nodes encoded, knowledge debt delta, any
       blockers surfacing in the handoff, and the fact that the loop has
       stopped (user can resume via /start).

     The message MUST be a real multi-line body built via
     `core/scripts/notify-build-payload.py` (notify-user Step 2). NEVER
     hand-write the email-send.sh JSON here (2026-07-07: a hand-built
     Title-only payload delivered an EMPTY body). On the empty-body refusal
     use the fallback below — never retry with a thinner payload.

     If no matching skill is registered, fall back to a
     `participants: [agent, user]` goal via `aspirations-add-goal.sh`
     titled `"User Notice: Session ended"` with
     `origin_signal: "idea:session-end-notification"`. Never block
     consolidation on notification failure — the handoff and archive
     are already persisted.)

### Execution Checklist (MANDATORY)

Before proceeding to Step 10, output a checklist accounting for EVERY step.
Each step must show a value from its own inline `{…}` enumeration (the row
defines the allowed values for that row — don't invent new ones).
Do NOT proceed without outputting this checklist.

```
CONSOLIDATION CHECKLIST:
  Triage:                          {lean|full}
  Step 0  Micro-Hypothesis Sweep:  {done|empty|skipped (lean)}
  Step 0.5 Unreflected Hyp Sweep:  {done|empty|skipped (lean)}
  Step 0.7 Gotcha Sweep:           {done|empty|skipped (lean)}
  Step 1  Encoding Queue:          {done|empty|skipped (lean)}
  Overflow Queue:                  {done|empty|skipped (file missing)|skipped (lean)}
  Step 2  Tree Encoding:           {done|empty|skipped (lean)}
  Step 2.25 Knowledge Debt:        {done|empty|skipped (lean)}
  Step 2.6  Experience Archive:    {done}
  Step 2.6  Encoding Weights:      {retired}
  Step 2.7  Conclusion Quality:    {done|empty|skipped (lean)}
  Step 2.8  Pending Questions:     retired (now goals)
  Step 2.9  Experience Distill:    {done|empty}              ← runs on both paths
  Step 3  Journal (structured):    {done}    ← MANDATORY
  Step 4  WM Archive:              {done}    ← MANDATORY
  Step 5  WM Reset:                {done}
  Step 6  Tree Rebalancing:        {done}
  Step 7  Skill Gap Review:        {done|skipped (stop_mode)}
  Step 7.5 Experience Mining:      {done|skipped (stop_mode)}
  Step 8  Skill Health:            {done|skipped (stop_mode)}
  Step 8.5 Aspiration Archive:     {done}
  Step 8.6 Curriculum Gates:       {done}
  Step 8.65 Meta-Strategy Review:  {done|skipped (file missing)}
  Step 8.7 User Goal Recap:        {done|skipped (stop_mode)}
  Step 8.87 Team State + Blockers: {done}
  Step 9  Handoff:                 {done}
  Step 9  Phase Cost Report:       {done|skipped (no markers)}
  Step 9.7 Notify User (stop_mode): {done|declined (already covered)|skipped (mid-loop)|skipped (disabled)|skipped (no matching forged skill)}
```

10. Restart Loop Cycle (skip in stop_mode):
    IF stop_mode == true:
        # Message is emitted via the Bash echo itself — never as a preceding
        # text step. Return-protocol: last action must be a tool call.
        Bash: echo "Consolidation complete (stop mode — no restart)."
        RETURN
    # INTENTIONAL RECURSIVE CALL: aspirations → boot → aspirations.
    # Context compression prevents unbounded growth. Do not "fix" this cycle.
    Invoke /boot
    Boot detects handoff.yaml → continuation mode (abbreviated report → fast loop handoff).
```

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
Normal path: `Invoke /boot` (Skill call) is the terminal action. Stop-mode path:
the `Bash: echo ...` in Step 10 above IS the terminal action — the message is
emitted from inside the Bash call, not as a preceding text step.
