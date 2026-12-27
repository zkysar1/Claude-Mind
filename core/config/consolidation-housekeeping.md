# Consolidation Housekeeping Digest

<!-- Derived from aspirations-consolidate/SKILL.md Steps 2.6-10. Sync date: 2026-04-04 -->
<!-- If editing full SKILL.md steps 2.6-10, update this file to match. -->

Fast-path consolidation: all encoding queues were empty (precheck verdict: FAST).
Steps 0-2.25 (micro-hypothesis sweep, unreflected hypothesis sweep, encoding queue
processing, tree encoding, knowledge debt sweep) are **SKIPPED**.
If encoding work is discovered mid-consolidation, invoke `/aspirations-consolidate`.

## Parameters (inherited from caller)

- `stop_mode` (boolean) — skip Steps 7, 7.5, 8, 8.7, 10 (Step 6 tree rebalancing runs always)
- `session_count`, `goals_completed_this_session`, `evolutions_this_session` (from orchestrator)

---

**Step 0: Load Conventions** — `Bash: load-conventions.sh aspirations pipeline experience journal handoff-working-memory session-state tree-retrieval goal-schemas coordination`
Read only paths returned. If output is empty, all conventions already loaded.

## Step 2.6: Experience Archive + Encoding Weights [MANDATORY]

```
Bash: experience-archive.sh
Encoding weight adjustment: RETIRED until experience records carry the weights
they were encoded with. They carry none (experience.py DEFAULT_FIELDS), and
utility_ratio reads times_useful, which is never written (experience.py, g-115-6898).
Report it as `retired`.
```

## Step 2.7: Conclusion Quality Sweep [summary-only]

```
tally = Bash: conclusion-audit.sh stats   # the same tally the full skill reads
IF tally.total > 0:
    Log: "Judgment quality: {total} conclusions ({negative} negative), {correct} correct, {wrong} wrong, {pending} pending. Avg signals: {avg_signals:.1f}"
    # Precheck confirmed conclusions == 0. If wrong conclusions ARE found
    # here (race condition), invoke /aspirations-consolidate for full pipeline.
```

## Step 2.8: Pending Questions Re-evaluation (retired)

RETIRED (g-115-13149 u7b-1c). An owner question is a goal, so there is no second
store to re-evaluate and no sweep to run. The goal lifecycle carries it: lane P
(`audit-user-to-agent`) grades an open question goal `question`, lane B
(`audit-deferred-defers`) and `human-blocked-defer-join` read its human_blocked
defer, `user-blocker-escalation-check` (precheck 0.5b.1c) ages it, and
`pending-questions-close.sh` closes it. Report this step as `retired`. Why the
sweep went, with its last reading: `core/config/rationale/precheck-gates.md`.

## Step 2.9: Experience Distillation (runs on both paths)

```
# Reads from experience archive, NOT WM queues — independent of encoding state
Bash: experience-clusters.sh
# One JSON read of the 30 most recent goal_execution records, grouped by
# tree_nodes_related (never --summary, which carries no tree_nodes_related;
# g-115-5730). Prints the nodes with 3+ records, the 5 largest, each with its
# records' content_path, then the deferred and below-threshold counts.

FOR EACH printed node:
    FOR EACH printed record of that node:
        Read {content_path}
        Extract: verbatim_anchors, key findings, exact values, failure sequences
    Read target tree node .md file
    Compose multi-paragraph synthesis preserving:
        - Specific technical detail (error messages, thresholds, sequences)
        - Patterns across experiences (what worked, what failed, why)
        - Decision rules with concrete conditions
        - Contradictions or evolution in understanding
    Edit target node .md with synthesized content
    Update node metadata: last_updated, article_count++
    Set last_update_trigger: {type: "experience-distillation", session: N}
    Check growth triggers (decompose_threshold, D_max)
    Log: "EXPERIENCE DISTILLATION: {node_key} enriched from {count} experiences"

Report: "Experience distillation: {distilled_count} nodes enriched, {printed below count} below threshold"
```

## Step 3 [MANDATORY]: Journal

```
Bash: consolidation-journal.sh --tier lean --reason "fast path" --articles "{Step 2.9 node keys, comma-joined}"
# Writes the entry (encoding counts 0) and Step 4's archive from one WM read.
# Exit 2 (WM unreadable, nothing written) or 3: log it, go on to Step 5.
```

## Step 4 [MANDATORY]: WM Archive

The Step 3 call, before Step 5's reset. Its stdout `carry` holds `counted_goals_this_session` (Step 8.65) and `known_blockers` (Step 9).

## Step 5: WM Reset

`Bash: wm-reset.sh`

## Step 6: Tree Rebalancing (runs always, including stop_mode)

```
IF stop_mode == true:
    # Small fixed budget — drains structural debt incrementally without
    # making /stop slow. Caps live in core/config/tree.yaml `stop_mode_caps`
    # (default 5 decomposes, 2 distills, others ≤1). Lane D Magic Wand #4.
    Invoke /tree maintain --stop-mode
ELSE:
    Invoke /tree maintain (ALL ops: DECOMPOSE, REDISTRIBUTE, DISTILL, SPLIT, SPROUT, MERGE, PRUNE, RETIRE)
Report structural changes to journal
```

NOTE: Pre-2026-05-08 this step was a deferral path under stop_mode + tight context
("deferred (stop_mode+tight)") which let candidates accumulate. The new behavior
honors the meta-principle in `core/config/modes/autonomous.md` "Stop-mode does
work" — /stop pays a small wall-clock cost (≤90s) to drain a few candidates per
invocation, instead of a zero cost that lets debt grow forever.

## Steps 7-8: Skill Maintenance (skip in stop_mode)

```
IF stop_mode != true:
  7. Bash: forge-gate-check.sh --all   # rc 2: gate failed
     Report counts, BLOCK reasons; PASS/WAIVED = forge-ready

  7.5. Bash: experience-read.sh --type goal_execution --recent 30
# NO --summary (g-115-5730): the grouping below keys on category AND skill,
# and the --summary line carries neither `skill` nor the full record.
       Read core/config/skill-gaps.yaml
       Group by category+skill. Clusters of 3+ → skill-gap-record.sh {"find"}; no match → register (max 3)
       Report: "{N} scanned, {M} new gaps, {K} strengthened"

  8. Read .claude/skills/_tree.yaml
     Bash: skill-evaluate.sh report
     Bash: skill-relations.sh discover
     Bash: skill-analytics.sh recommendations
     Report: active skills, gaps, quality summary, recommendations
```

## Step 8.5: Aspiration Archive Sweep

`Bash: aspirations-archive.sh`

## Step 8.6: Curriculum Gate Evaluation

`invoke /curriculum-gates`

## Step 8.65: Meta-Strategy Session Review

```
Bash: meta-session-impk.sh --since <WM session_start> [--goal-ids <session's goal ids>]
Log the printed line (session imp@k, delta, UP/DOWN past 0.1, values to write)
IF status ok: meta-set.sh meta.yaml overall_imp_k / last_session_imp_k / sessions_evaluated
  with the printed values (overall = cumulative mean over sessions)
ELSE (meta files absent, or no entries this session): write nothing
```

## Step 8.7: User Goal Recap (skip in stop_mode)

```
IF stop_mode != true:
    Bash: open-user-goals.sh   # LIVE store, open statuses; the compact summary is bounded (g-115-13848)
    IF count > 0: output visible recap with goal IDs and titles   # rc != 0 = unavailable, never 0
    Store count for handoff
```

## Step 8.9: Release Held Claims

Releases only what THIS session holds, from both queues, with a pairable release
post per world goal: the same call /stop makes (producer C in
test_release_announce_pairing.py). The old loop here keyed on the agent name, so
it also released a worker Body's live claims (same agent name, other box;
g-306-194) and posted one untagged "Session ending" status no claim check can
pair. Legacy claims with no `claimed_by_sid` stay for stranded-claim-sweep.

```
Bash: MIND_AGENT={agent} py -3 core/scripts/body-claims-release.py --agent {agent} --sid "$MIND_SID" || true
# nothing-held / released: clean. residue (rc 1): name what it lists in the
# handoff. error (rc 2, e.g. empty $MIND_SID): nothing was released; say why.
```

## Step 9: Continuation Handoff

The long form. In a stop, if you can't write the file, go on: graceful-stop D4.1
writes a short one from one sentence of yours.

```
Bash: goal-selector.sh → get top-ranked goal for next session
Write agents/<agent>/session/handoff.yaml:
  session_number: {session_count}
  timestamp: "{ISO 8601}"
  last_goal_completed: "{last goal id}"
  goals_in_progress: [{in-progress goal IDs}]
  hypotheses_pending: {from pipeline-read.sh --counts → active}
  next_focus: "{recommendation}"
  first_action:
    goal_id, score, reason (from goal-selector.sh)
    effort_level (this session's last Phase 2.5 verdict; Phase 2.5 recomputes it on resume)
  decisions_locked:
    # Carry forward unexpired (session delta <= 3), classify kind: strategy|world_claim
    - decision, made_session, reason, kind, evidence_strength
  session_summary:
    goals_completed: {count}
    goals_failed: {count}
    key_outcomes: ["{outcome 1}", "{outcome 2}"]
  known_blockers_active:
    # From Step 4 WM archive data (WM was reset)
    - blocker_id, reason, affected_skills, detected_session
  knowledge_debts_pending: []  # None — fast path had no debts
  user_goals_pending:
    # From Step 8.7, or aspirations compact if 8.7 skipped
    count: {N}
    goals: [{id, title}]
  meta_state:
    improvement_velocity_trend: "{from Step 8.65}"
    Bash: meta-experiment.sh list --active → active_variant or null
    meta_changes_this_session: {count}
  consolidation_meta:
    triage_tier: "lean"
    # Increment counter — must match aspirations-consolidate/SKILL.md Step 9
    consecutive_lean_sessions: {prior_lean + 1}  # read from previous handoff, default 0
```

## Execution Checklist (MANDATORY)

Output this checklist before Step 10. Each step: `done`, `empty`, `skipped (stop_mode)`, `skipped (file missing)`.

```
CONSOLIDATION CHECKLIST:
  Step 0  Micro-Hypothesis Sweep:  empty (fast path)
  Step 0.5 Unreflected Hyp Sweep:  empty (fast path)
  Step 1  Encoding Queue:          empty (fast path)
  Overflow Queue:                  empty (fast path)
  Step 2  Tree Encoding:           empty (fast path)
  Step 2.25 Knowledge Debt:        empty (fast path)
  Step 2.6  Experience Archive:    {done}
  Step 2.6  Encoding Weights:      {retired}
  Step 2.7  Conclusion Quality:    {done|empty}
  Step 2.8  Pending Questions:     retired (now goals)
  Step 2.9  Experience Distill:    {done|empty}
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
  Step 8.9 Release Claims:         {done}
  Step 9  Handoff:                 {done}
```

## Step 10: Restart (skip in stop_mode)

```
IF stop_mode == true:
    Output: "Consolidation complete (stop mode — no restart)."
    RETURN
invoke /boot
# Boot detects handoff.yaml → continuation mode (abbreviated report → fast loop handoff).
```
