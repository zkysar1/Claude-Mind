---
name: boot
description: "Entry point for autonomous mode — runs the status report (hypothesis readiness, pipeline state, accuracy stats, meta-memory counts), invokes /prime for full context load, then hands off to the /aspirations loop. Use only when /start activates autonomous mode or when recovering the loop after autocompact. NEVER invoke from assistant or reader mode; those modes use /prime alone without handing off to the loop."
user-invocable: false
triggers:
  - "/boot"
execution_history:
  total_invocations: 0
  outcome_tracking:
    successful: 0
    unsuccessful: 0
    success_rate: 0.0
  last_invocation: null
  known_pitfalls: []
  reconsolidation_trigger: "After 10 invocations with declining success rate, trigger skill review"
conventions: [aspirations, pipeline, session-state, handoff-working-memory, secrets, reasoning-guardrails, tree-retrieval, pattern-signatures, journal, curriculum, coordination]
minimum_mode: autonomous
revision_id: "skill-bootstrap-boot-c07cfd"
previous_revision_id: null
---

# /boot — Session Entry Point & Status Report

Read `core/config/status-output.md` for status line formats (session boundary, goal start, etc.).

The **single entry point** for each session. Resolves pending hypotheses (catch-up), generates a comprehensive status report, then hands off to `/aspirations loop` for perpetual execution. Auto-invoked by /start or during inline restart. Requires RUNNING agent-state.

**Key design**: Boot calls `/review-hypotheses --resolve` (detect outcomes) but does NOT trigger learning. Learning happens downstream when `/aspirations loop` picks up goals that call `/review-hypotheses --learn`.

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

## Phase -3: Agent State Gate Check

Bash: `session-state-get.sh` → read output.

IF output is "UNINITIALIZED" → ABORT: "Agent not initialized. User must run /start."
IF output is "IDLE" → ABORT: "Agent is stopped. User must run /start to resume."
IF output is "RUNNING" → PROCEED.

This gate means boot can ONLY run when /start has set agent-state to RUNNING.

## Phase -2.5: Crash Recovery Detection

Check for crash marker left by StopFailure hook (an API error ended the previous session):

```
IF file exists agents/<agent>/session/crash-marker:
  Read content (format: "<timestamp> <error_type> sid=<session-id>")
  Log: "⚠ Previous session ended abnormally — <error_type>"
  Log the crash-marker content for diagnostics
  Delete agents/<agent>/session/crash-marker
```

## Phase -2: State Initialization (First Boot)

Run the deterministic init scripts. They create world/ (collective state), <agent>/ (per-agent state),
and meta/ (meta-strategies) from core/config/ `initial_state:` sections.
Idempotent — each exits immediately if its .initialized marker already exists.

```
Run: bash core/scripts/init-mind.sh $MIND_AGENT
IF exit code != 0: ABORT with error message
Run: bash core/scripts/commons-primer.sh birth  # never aborts; first entry per env
```

Note: init-mind.sh includes migration detection. If world/aspirations.yaml exists
without world/aspirations.jsonl, it auto-runs aspirations-migrate.sh.

## Phase -1.5: Session Temp Cleanup (advisory)

Surface orphan files in `agents/<agent>/session/` so the agent can register them in the
manifest or file a Maintain goal. This phase does NOT delete — the single source
of truth for "what belongs in session/" is `core/config/session-manifest.yaml`,
and `/start --recover` handles actual cleanup via `session-manifest-clear.sh`.

```
Bash: session-desync-check.sh
# Advisory only — does NOT delete. On [info] orphan warnings, invoke
# /create-aspiration from-followup with the filename + writer + proposed
# recovery_action, or file a Maintain goal if the file is non-framework.
```

## Phase -1: Persona Activation

Step 1 is UNCONDITIONAL — the only persona write in the autonomous path; 2-3 are legacy no-ops:

1. Bash: `session-persona-set.sh true` — starting the loop always means full agent mode
2. Read `agents/<agent>/profile.yaml`. If `persona:` key is missing, append persona defaults from `core/config/profile.yaml` `initial_state.persona`
3. Read `agents/<agent>/profile.yaml`. If `focus` key is missing, add `focus: null` (migration for pre-focus installations)

## Phase -0.5: Environment Check

Non-blocking check for secrets/credentials availability. Never aborts boot.

```
Bash: bash core/scripts/env-credential-goals.sh
# Prints one ENV line (skipped with no .env.example; no .env.local; the missing
# keys; or N configured) and, per missing key, whether an open goal covers it.
# Its dedup reads the live store, open goals only, by title and description
# (g-115-6720). IF any key reads "needs a goal":
Bash: bash core/scripts/env-credential-goals.sh --apply --asp <the infrastructure aspiration, or first active asp-NNN>
# It files "Add <KEY> to .env.local" (participants [user], MEDIUM, with an
# `env-read.sh has <KEY>` command_check). Exit 0 always. PROCEED to Step 0.
```

## Step 0: Run Aspiration Engine Pre-Checks

Before generating the report:
1. Bash: `load-aspirations-compact.sh` → IF path returned: Read it
   (compact data has IDs, titles, statuses, priorities, categories, skills, recurring, participants, blocked_by, deferred, args — no descriptions/verification)
   Bash: `aspirations-read.sh --meta` (readiness gates, session_count)
2. Run completion check runners (from `/aspirations` Phase 0)
3. Auto-complete user credential goals:
   ```
   IF .env.example exists:
     Bash: env-read.sh status
     For each user goal with a command_check of `env-read.sh has <KEY>`:
       Bash: env-read.sh has <KEY>
       IF exit 0: mark goal completed via aspirations-update-goal.sh
       Log: "AUTO-COMPLETED: {goal.id} — {KEY} now available in .env.local"
   ```
4. Bash: `recurring-schedule.sh` → `recurring` (open recurring goals' due times; feeds Steps 7-8)
5. Check for newly unblocked goals
6. Read `core/config/evolution-triggers.yaml` and check performance-based triggers for evolution flags

## Step 0.5: Continuation Detection (Auto-Session)

Check for `agents/<agent>/session/handoff.yaml` to detect auto-continuation from a previous session:

```
IF agents/<agent>/session/handoff.yaml EXISTS (auto-continuation / inline restart from consolidation):
    1. Read handoff.yaml for previous session state
    1a. CURRENCY GATE (g-115-4671, g-115-5313) — the handoff may be a RESURRECTED
        copy (own-cloud read-through re-materializes a locally unlinked one), and a
        stale first_action would reach the loop as a pre-scored top pick, so this
        gate sits BEFORE sub-step 2. It refuses when EITHER staleness arm breaches
        (journal-minus-handoff, wall-clock-minus-handoff; `stale_arms` names which).
        # WHY: core/config/rationale/boot-handoff-currency-gate.md § Why the gate exists
        Bash: `bash core/scripts/handoff-currency-check.sh --json`
        IF exit code == 2 (STALE):
            Output: "HANDOFF STALE — {reason from JSON}. Ignoring the carried
                     handoff and running a FULL boot instead."
            Delete handoff.yaml (same consume as sub-step 5) so the stale copy
            is not re-read next boot, then SKIP the remaining sub-steps of this
            branch and execute the `NOT EXISTS (user-initiated)` branch below.
            Do NOT extract first_action, decisions_locked, or session_summary
            from it — every one of those carries forward stale context.
        ELSE (0 = current, or the gate skipped/failed open):
            Continue to sub-step 1b.
        Fails open on its own dependency errors and announces every decline on
        stdout. Threshold: HANDOFF_CURRENCY_MAX_DAYS, default 3.
    1b. Read agents/<agent>/self.md (Self must be in working context even during fast auto-resume)
    1b2. Bash: world-cat.sh program.md  # The Program must be in working context even during fast auto-resume
    1c. User Goals Resume:
        IF handoff.user_goals_pending exists and count > 0:
            Output: "USER GOALS: {count} items waiting for your input"
    1d. Credential Check (runs every session — inlined from Phase -0.5):
        IF .env.example exists at repo root:
            Bash: env-read.sh missing → parse JSON array
            IF array is non-empty (missing keys exist):
                Output: "ENV: Missing credentials: {list}"
                For each missing key:
                    Bash: the two Phase -0.5 "Goal creation for missing credentials" queries for {KEY_NAME}
                    IF neither returns a goal for this key:
                        Add goal to first active aspiration via aspirations-add-goal.sh:
                            (follow Phase -0.5 "Goal creation for missing credentials" schema)
            ELSE:
                Output: "ENV: All credentials configured"
    1e. Auto-Complete User Credential Goals (inlined from Step 0 sub-step 3):
        IF .env.example exists:
            Bash: env-read.sh status
            Bash: load-aspirations-compact.sh → IF path returned: Read it
            (compact data has IDs, titles, statuses, participants — no descriptions/verification)
            Find user goals with command_check of env-read.sh has
            For each such goal:
                Bash: env-read.sh has <KEY>
                IF exit 0: mark goal completed via aspirations-update-goal.sh
                Log: "AUTO-COMPLETED: {goal.id} — {KEY} now available in .env.local"
    2. Extract first_action (if present) — pre-scored goal for immediate execution.
       Bash: `bash core/scripts/first-action-pointer.sh save --goal {first_action.goal_id}`   # disk copy; step 5 deletes the file
    3. Bash: `bash core/scripts/handoff-resume.sh --seed-debts`   # before step 5 consumes the file
       Carry its `decisions_locked` forward. The script applied the expiry rules:
       current_session - made_session > 3, or for a world_claim with weak evidence
       a delta of 1 and moderate evidence 2 (current_session = session_number + 1).
       FOR EACH decisions_expired row: Log "EXPIRED ({expired_because}): {decision}";
       for a world_claim, clear deferred_until/defer_reason on any goal citing it.
       decisions_missing_kind > 0 is a schema violation (every entry needs kind): say so.
       Exit 2: the handoff did not parse or the debt seed failed; its error says which.
    4. Extract session_summary (if present) — structured context from prior session
    4b. Knowledge Debt Resume: the step-3 call seeded the knowledge_debt slot
        (debts with sessions_deferred >= 2 promoted to HIGH; debts_seeded true).
        IF debts_carried > 0: Report: "DEBTS CARRIED: {debts_carried} pending ({debts_high} HIGH)"
    4c. Critical Path Resume: Output each line of the step-3 call's critical_path_lines
        (empty when the handoff names no primary blocker).
    4d. Pending-Deploys Carry-Over (SG-c, g-115-2688-c / g-115-2719):
        IF handoff.pending_deploys exists and is a non-empty list:
            Output: "PENDING DEPLOYS: {count} unverified deploy(s) carried over from last session — {repo}@{sha[:7]} (goal {goal_id}) for each entry"
            # Awareness surface only — no action needed here. The persisting
            # agents/<agent>/session/pending-deploys.yaml store (NOT deleted with
            # handoff.yaml at step 5) stays the source of truth: SG-b's all-sweep
            # (iteration-close do_productivity_check) re-probes each entry on the
            # first iteration and clears/re-files Unblocks as verdicts resolve.
    5. Delete handoff.yaml (consumed)
    6. Bash: `session-signal-clear.sh loop-active` (cleanup from previous cycle)
    6d. Bash: `session-signal-clear.sh stop-loop` (stale stop signal cleanup)
    7. Output abbreviated status:
       "## Auto-Continuation from Session {N}
       {hypotheses_pending} hypotheses pending.
       Previous: {session_summary.goals_completed} goals completed.
       Key outcomes: {session_summary.key_outcomes}.
       Curriculum: {curriculum_stage_name} ({gates_passed}/{gates_total} gates).
       Last consolidation: {consolidation_meta.triage_tier} ({consolidation_meta.consecutive_lean_sessions} consecutive lean).  ← omit line if consolidation_meta absent
       First action: {first_action.goal_id}{foreign_badge} ({first_action.reason}).
         (foreign_badge = " [foreign: {cross_world_origin}]" when first_action.goal_id's
          record in the aspirations data read at sub-step 1 carries a non-null
          cross_world_origin — g-336-12; empty for native goals so they render unchanged.)
       Meta: imp@k {last_session_imp_k} ({trend}) | {active_variant or 'baseline'} | {meta_changes} changes.
       Resuming aspirations loop."
       (Curriculum line: read from Bash: curriculum-status.sh. If not configured, omit line.)
    8. Run Step 1.5 (resolve catch-up) — always check for new resolutions
    8.5. Context Priming (continuation):
        # Look up first_action.goal_id's category from aspirations data (read at sub-step 1)
        invoke /prime --category {goal_category}
    9. SKIP Steps 2-9 (no full dashboard needed for auto-continuation)
    10. Jump directly to Step 10 → handoff to /aspirations loop
        Pass first_action and decisions_locked to the loop

IF agents/<agent>/session/handoff.yaml NOT EXISTS (user-initiated):
    1. Bash: `session-signal-clear.sh loop-active` (cleanup from crashed session)
    1d. Bash: `session-signal-clear.sh stop-loop` (stale stop signal cleanup)
    2. Proceed with full boot (Steps 1.5 through 12)
```

## Step 1.5: Resolve Pending Hypotheses (Catch-Up)

Before generating the report, catch up on any hypotheses that resolved since the last session:

```
invoke /review-hypotheses --resolve

This will:
  - Check all active hypotheses for resolution (via web research, sub-skills, or timestamp)
  - Move resolved hypotheses from active → resolved
  - Set reflected: false on each (learning happens later via /aspirations)
  - Return resolve_result with newly_resolved count, triggered reviews

Store resolve_result for use in report steps below.
If no active hypotheses exist, this is a no-op.
```

## Step 1.7: Team State (Situational Awareness)

Read the shared team state and this agent's pending inbound handoffs in one call:

```
Bash: boot-team-state.sh
```

It prints the Team State block (strategic focus, last 3 completions, active
blocker count), appends this agent to `strategic_focus.acknowledged_by` when
missing, runs `team-state-init.sh` on a first boot, and renders
`status.sh --field handoffs_inbound` (goals routed via `handoff_to: <AGENT_NAME>`
still pending or in progress: count, oldest age, top ids) so the agent picks them
up before baseline scoring.

If it prints `▸ WARN: status.sh --field handoffs_inbound failed`, do NOT record or
narrate "no pending handoffs": the count is unmeasured, which is a different claim
from zero (g-318-80: a failed status.sh leaves stdout empty, which a naive parse
reads as zero). The single scan of `aspirations.jsonl` stays in `status.py`
`collect_handoffs_inbound()`; change it there so `status.sh` and boot stay consistent.

## Step 2: Gather All State

Read all state files (including freshly updated data from Step 1.5):
```
agents/<agent>/self.md                                 → agent Self (core purpose)
world/program.md                                → The Program (world shared purpose)
core/config/profile.yaml                          → system config, evaluation framework (framework)
agents/<agent>/profile.yaml                           → strategy parameters, evaluation state (mutable state)
Bash: aspirations-read.sh --active           → aspirations and goals
Bash: aspirations-read.sh --meta             → readiness gates, session_count, last_updated
agents/<agent>/prep-tasks.yaml                        → pending tasks
world/sources.yaml                           → information source tracking
Bash: pipeline-dashboard.sh                  → stage table, active rows, accuracy (Steps 4-6, 8)
Bash: pipeline-read.sh --meta                → pipeline metadata
meta/meta-knowledge/_index.yaml             → meta-memory (strengths, weaknesses)
world/knowledge/patterns/violations.md       → recent violations (if exists)
agents/<agent>/experiential-index.yaml               → experiential memory cross-references
Bash: journal-read.sh --meta                → session-level totals for episodic retrieval
Bash: journal-read.sh --latest              → context from last session
Bash: tree-read.sh --children root          → all depth-1 nodes with file
For each depth-1 node: read its .md file    → capability level summaries
Bash: curriculum-status.sh                  → curriculum stage, unlocks, gates
Bash: meta-read.sh meta.yaml                    → meta-strategy state (imp@k, evaluations)
Bash: velocity-window.sh --last 5              → last 5 entries for trend
Bash: meta-experiment.sh list --active          → active A/B experiments
Bash: bash core/scripts/learning-ratio.sh       → one-line framework-vs-domain learning ratio
```

Display the learning ratio line verbatim in the dashboard — a single line showing the
current mix of framework-meta, product-domain, and other learning across
the operational stores, with the plan's targets inline (framework ≤ 25%, domain ≥ 30%).
If the script fails or is missing, skip silently.

Display Self and The Program prominently in the dashboard:
```
═══ SELF ══════════════════════════════════════
[contents of agents/<agent>/self.md body — everything after the YAML front matter]
```
If agents/<agent>/self.md is empty or missing, display: "SELF: Not configured — run /start to set up."

```
═══ THE PROGRAM ════════════════════════════════
[contents of world/program.md]
```
If world/program.md is empty or missing, display: "PROGRAM: Not set — define via /start."

## Step 2.7: Context Priming

Load domain knowledge into active context before generating the dashboard.
This transforms the session from "index-aware" to "domain-aware".

```
invoke /prime
```

Prime auto-detects RUNNING state, reads aspirations and focus directive,
and loads the most relevant tree node content, guardrails, reasoning bank,
and pattern signatures. See `/prime` SKILL.md for full details.

## Step 3: Hypothesis Readiness Dashboard

```
Bash: bash core/scripts/boot-report.sh readiness
```
Show the section as printed: six core gates, YES/NO with counts, and the stage
(0-2 BOOTSTRAPPING, 3-4 OPERATIONAL, 5 LEARNING, 6 MATURE). Gates are
domain-specific and evolve: add rows for your own below the six. Exit 2: a
store was unreadable; show its message, not a count.

## Step 4: Pipeline Summary

Render from pipeline-dashboard.sh; do not recount records.
```
Bash: pipeline-summary.sh
```
Display its three tables as printed: count, oldest formed date and next step
per stage; the active and measurement-pending hypotheses, soonest deadline
first; and those resolving within 48 hours, overdue first. Add a status or
trend note to a row only where you know one beyond the record.

## Step 5: Accuracy & Meta-Memory

```
### Accuracy Stats

Overall: {N}/{M} ({X}%)
Last 5 hypotheses: {X}%
Trend: {Improving/Declining/Stable}
Best category: {category} ({X}%)
Worst category: {category} ({X}%)
Confidence calibration: {well-calibrated | overconfident | underconfident}

### Self-Model (Meta-Memory)

**Strengths**: {categories where accuracy > 70%}
**Weaknesses**: {categories where accuracy < 50%}
**Blind spots**: {categories never attempted}
**Exploration ratio**: {X}% (1.0 = all exploration, 0.0 = all exploitation)

### Source Reliability (top 5)
| Source | Times Used | Reliability | Category |
|--------|----------|------------|---------|
| ... | 12 | 75% | politics |

### Knowledge Coverage
| Category | Articles | Depth | Freshest | Stalest |
|----------|----------|-------|----------|---------|
| {category-a} | N | moderate | YYYY-MM-DD | YYYY-MM-DD |
| {category-b} | N | shallow | YYYY-MM-DD | YYYY-MM-DD |

### Meta-Strategy Status
**Improvement Velocity**: {meta.yaml.last_session_imp_k} (trend: {improving|stable|declining based on delta})
**Meta Evaluations**: {evaluation_count} total ({total_meta_changes} strategy changes)
**Active Experiment**: {experiment id + description, or "none — baseline strategies active"}
**Strategy Files**: {count of meta/ strategy files with non-default content}
```

## Step 5b: Context Health Check

Monitor knowledge freshness, contradiction, and declining reliability:

```
### Context Health

Bash: context-health.sh   # one JSON line: every check below, with fields_seen

1. STALE KNOWLEDGE: `stale_knowledge.stale_and_corrected` (node not updated in
   14+ days AND read by a CORRECTED hypothesis):
     FLAG: "STALE + CORRECTED: {node} — last updated {date}, cited in {hypotheses}"
   `declining_patterns` (active signature, 5+ uses, under 50%):
     FLAG: "DECLINING PATTERN: {id} — {confirmed}/{total} ({pct}%)"

1b. KNOWLEDGE DEBT CHECK:
   knowledge_debt = Bash: wm-read.sh knowledge_debt --json
   IF knowledge_debt has items:
     For each HIGH priority debt:
       FLAG: "KNOWLEDGE DEBT (HIGH): {node_key} — {reason} (deferred {N} sessions)"
     Report count summary in health dashboard

2. CONTRADICTION: `contradictions` (nodes with interference_with):
     FLAG: "CONTRADICTION: {node} ↔ {with} — requires resolution"

3. SOURCE RELIABILITY: `unreliable_sources` (under 50% over 5+ uses):
     FLAG: "UNRELIABLE SOURCE: {source} — {pct}% over {uses} uses"

4. CONTEXT QUALITY: `context_quality` (experiential-index by_context_quality):
   Report: "Context helpful in {helpful}/{total} hypotheses ({helpful_pct}%), misleading in {misleading}"

A zero with zero `fields_seen` means no record carries the field: say so, not ALL CLEAR.

Output format:
| Check | Status | Details |
|-------|--------|---------|
| Stale knowledge | {N flags} | {brief list} |
| Contradictions | {N flags} | {brief list} |
| Source reliability | {N flags} | {brief list} |
| Context quality | {misleading} misleading | {helpful_pct}% helpful |

If all clear: "Context health: ALL CLEAR — no staleness, contradictions, or reliability issues detected."

### Temporal Validity Alerts
From `temporal_validity.stale` (front-matter last_confirmed older than its
staleness_days, default 7). Report each:
"STALE KNOWLEDGE: [node] last confirmed [days] days ago (threshold: [staleness_days] days)"
Prioritize them for re-research or confirmation.
```

## Step 5C: Cross-Session Reflection

Bash: `cross-session-scan.sh` (last 5 sessions' goals joined to categories and accuracy; exit 2: report the section unavailable). Judge:
1. **Repeated topics** (`repeated`, `improved` false or null): stale strategy alert?
2. **Coverage gaps** (`untouched`, the 15 with most open goals; `unmapped_goal_ids` got no category): blind spot alert?

No per-session signature triggers are stored; `encoding-select.sh` applies the overflow `deferred_count` rule. Report under "Cross-Session Insights".

## Step 6: Accuracy Summary

From pipeline-dashboard.sh `accuracy` (this_week, this_month, overall, by_category):

```
### Accuracy Summary

| Period        | Confirmed | Total    | Accuracy |
|---------------|-----------|----------|----------|
| This Week     | {wk_c}    | {wk_t}  | {wk_a}% |
| This Month    | {mo_c}    | {mo_t}  | {mo_a}% |
| All-Time      | {at_c}    | {at_t}  | {at_a}% |

### Accuracy by Category
| Category          | Confirmed | Total  | Accuracy |
|-------------------|---------|--------|----------|
| {best category}   | {c}     | {t}    | {a}%     |
| {2nd best}        | {c}     | {t}    | {a}%     |
| {worst category}  | {c}     | {t}    | {a}%     |

### Active Hypotheses
{N} hypotheses outstanding, awaiting resolution
```

## Step 6b: Capability Dashboard

Display the memory tree capability levels:

```
## Capability Dashboard (Memory Tree)

| Domain | Topic | Level | Confidence | Trend |
|--------|-------|-------|-----------|-------|
| (populated from tree nodes in world/knowledge/tree/) |

Read actual values from L1 domain files (world/knowledge/tree/*.md) YAML front matter.
On first boot with no nodes beyond L1: "No capability data yet — explore a domain first."

Recent capability changes: {list any level transitions since last boot}
Next capability unlock: {which topic is closest to next threshold}
```

Bash: competence-assess.sh --read
Read agents/<agent>/profile.yaml for focus:
Report: "Stage: {stage} | Highest capability: {highest_capability} | Exploration budget: {exploration_epsilon}%"
If focus is set: append "| Focus: \"{focus text}\""

### Step 6b.5: Curriculum Stage

Display the agent's current curriculum stage, unlocks, and gate progress.
Data source: `curriculum-status.sh` output from Step 2.

```
IF curriculum-status.sh shows configured: true:
    ### Curriculum Stage

    Current: {stage_name} ({current_stage})
    Unlocks: self_edits={yes/no} | forge={yes/no} | parallel={yes/no}
    Gates: {gates_passed}/{gates_total} passed

    | Gate | Status | Current | Required | Description |
    |------|--------|---------|----------|-------------|
    | {gate.id} | PASS/FAIL | {current_value} | {threshold} | {description} |

    Next promotion: {next_stage name, or "Terminal stage — fully autonomous"}
    Promotion requires: {plain-language description of remaining gates}

IF curriculum-status.sh shows configured: false:
    "Curriculum: Not configured — agent has no staged capability restrictions."
```

### Step 6c: Domain Health Summary

One call prints the section, a health figure per L1 domain:

```
Bash: bash core/scripts/domain-health.sh
```

It reads the weights, `min_data_threshold` and `competence_mapping` from
`core/config/tree.yaml` `domain_health`, takes the leaves under each depth-1 node,
and scores populated leaves (article_count above 0): health = capability weight x
mean level score + coverage weight x populated/all + confidence weight x mean
confidence. A domain under the threshold reads "No data"; a read that failed reads
"unreadable" and is named under Errors. Show the section as printed (`--json` gives
the same numbers as one object). With no domain scored it prints
"Domain health: insufficient data across all domains."

## Step 7: Aspiration Progress

```
### Aspiration Progress

| Aspiration | Priority | Progress | Status | Cooldown |
|-----------|----------|----------|--------|----------|
| asp-001: Explore and Learn | HIGH | 0/1 goals | active | — |

### Recurring Goals
| Goal | Interval | Last Done | Next Due | Status |
|------|----------|----------|----------|--------|
| (one row per `recurring.rows` entry: interval_hours, lastAchievedAt, next_due, state) |

### Goals Ready to Execute (unblocked)
1. g-001-01: Identify learning domain (priority score: 5.0)
```

## Step 8: Alerts & Triggered Reviews

```
### Alerts

- Hypotheses resolving within 48 hours: {list}
- Stale discovered records (> 7 days unactioned): {list}
- Goals blocked for > 3 days: {list}
- Recurring goals overdue: {recurring.rows with state "due"}
- Knowledge articles going stale (> 30 days): {list}
- Research queue items pending > 14 days: {list}
- Accuracy dropping (last 5 below last 10): {flag}
- Confidence calibration significantly off: {flag}
- Status report: last generated {from agents/<agent>/session/last-report-timestamp or "never"}

### Triggered Reviews
{List any auto-review triggers from resolve_result.triggered_reviews (from Step 1.5)}
```

## Step 9: Prep Tasks

```
### Prep Tasks Due

| ID | Task | Status | Blocked By |
|----|----|--------|-----------|
| pt-001 | Test API connectivity | not-started | — |
| pt-002 | Research categories | not-started | pt-001 |
```

## Step 10: Recommended Next Actions & Handoff

Based on all gathered data, prioritize actions:

```
### Recommended Next Actions

1. {Highest priority — critical blocker or expiring deadline}
2. {Second priority — unblocked goal with highest score}
3. {Third priority — recurring goal coming due}
4. {Fourth priority — discovery action if pipeline is thin}

### Unlearned Hypotheses
{N} hypotheses resolved but not yet reflected on — /aspirations loop will handle learning.
(This count comes from resolve_result.newly_resolved in Step 1.5)
```

After displaying the report, **hand off to the perpetual loop**:

```
invoke /aspirations loop
```

The aspirations loop will pick up fresh resolved data (reflected: false) and select learning goals automatically.

## Step 11: Journal Entry

Append the boot block to today's journal .md (journal.jsonl is State Update Step 7's):

```
Bash: bash core/scripts/boot-report.sh journal --stdin <<'EOF'
<today's focus, one line>
<count> (<brief alert list>)
EOF
```
It reads the other fields from the stores ("unavailable" where one cannot be read),
writes "## Boot — HH:MM" and reads it back. Exit 2: nothing written. Exit 3: it did not land.

## Step 12: Evolution Check

Bash: bash core/scripts/evolution-trigger-check.sh   # accuracy_drop and consecutive_losses per category, from the pipeline
Read aspiration state: Bash: `aspirations-read.sh --active`
Read evolution history: Bash: meta-cat.sh evolution-log.jsonl
1. Review the fired triggers and accuracy trends
2. Review meta-memory changes since last evolution
3. Propose aspiration changes
4. Output evolution recommendations in the report
5. Suggest: `/aspirations evolve`

---

## Chaining

- **Called by**: `/start` (user command), `/aspirations` session-end consolidation (inline restart)
- **Calls**: `/prime` (context priming — Step 2.7 full, Step 8.5 continuation), `/review-hypotheses --resolve` (catch-up on resolutions, NO learning), `/aspirations` completion checks (Phase 0), `/aspirations loop` (handoff to perpetual heartbeat)
- **Does NOT call**: `/reflect` (learning happens downstream via `/aspirations` goals calling `/review-hypotheses --learn`)
- **Auto-session**: When `agents/<agent>/session/handoff.yaml` exists, runs in continuation mode (abbreviated report, fast handoff).

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
Boot's terminal action is `Skill('aspirations')` (handoff to the perpetual heartbeat).
Never end boot with a text summary after the handoff.
