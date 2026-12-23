---
name: aspirations-complete-review
description: "Reviews aspirations approaching completion: sweeps remaining goals for outstanding work, checks motivation fulfillment, runs the maturity gate (Phase 7.4 intent satisfaction), decides archival or continuation, and creates replacement aspirations. Use whenever an aspiration reaches high completion_ratio, the zombie scan (aspirations-precheck Phase 0.5.0a) surfaces high-completion-stale-blocked aspirations, or an aspiration's last executable goal finishes."
user-invocable: false
parent-skill: aspirations
conventions: [aspirations, goal-schemas, experience]
companion_scripts:
  - core/scripts/completion-review.sh
  - core/scripts/completion-review.py
minimum_mode: autonomous
execution_history:
  total_invocations: 0
  outcome_tracking:
    successful: 0
    unsuccessful: 0
    success_rate: 0.0
  last_invocation: null
revision_id: "skill-bootstrap-aspirations-complete-review-2cea10"
previous_revision_id: null
---

# /aspirations-complete-review — Aspiration Completion Review

Invoked by the orchestrator when an aspiration has ALL non-recurring goals completed: sweeps
outcomes for outstanding work, checks needle/motivation fulfillment, decides archive vs reopen.

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

## Inputs (from orchestrator)

- `asp`: The completing aspiration object (from compact loader)
- `goal`: The goal that triggered completion (last completed goal)
- `goals_completed_this_session`: Counter for maturity check
- `source`: Queue origin (`"world"` or `"agent"`) — pass `--source {source}` to all `aspirations-*.sh` calls

## Outputs (to orchestrator)

- `goals_added_to_completing_asp`: Count of new goals added (if > 0, aspiration is reopened)
- `should_archive`: Boolean (true if aspiration should be archived)

## Phase 7: Aspiration-Level Check

One script call reads the aspiration and returns the route this review takes,
with the data that route needs. The rules (recurring guard, Phase 7.4 gates,
Step 7.5.1-7.5.2 scans, dedup, the title / priority / origin_signal mapping,
Phase 7.6 maturity) live in `completion-review.py`; the judgment stays here.

```
Bash: completion-review.sh scan {asp.id} --source {source}
scan = parse JSON
# exit 1 + route null: the aspiration could not be read → RETURN (should_archive = false, goals_added = 0).
# exit 1 + a route: a read inside the review failed (scan.failures names it). Never archive on
# an incomplete scan: RETURN (should_archive = false, goals_added = 0) and leave the next pass to retry.
```

| `scan.route` | Meaning | Next |
|---|---|---|
| `recurring_open` | recurring goals, non-recurring work left | RETURN (false, 0) |
| `already_processed` | Functionally Complete Path already fired | RETURN (false, 0) |
| `functionally_complete` | recurring goals, every non-recurring goal terminal | Functionally Complete Path below |
| `work_remains` | unfinished goals, not all blocked | RETURN (false, 0) |
| `blockers_fresh` | all blocked, one blocked < `phase_7_4_min_blocked_hours` (or no `blocked_since`) | RETURN (false, 0) |
| `intent_candidate` | all blocked and stale | Phase 7.4 |
| `review` | no unfinished goals | Phase 7.5 |

### Functionally Complete Path

Runs before the standard recurring guard (the routes above). The aspiration's
purpose is met; only monitoring remains. It is never archived (the data layer
blocks it), but replacement work is generated. The `functionally_complete_at`
guard makes it fire once: a stamped aspiration routes `already_processed`.

```
# ASPIRATION-FIELD setter, NOT aspirations-meta-update.sh (g-115-2592: that
# one wrote a spurious meta key and dropped the timestamp → zombie re-flags).
Bash: aspirations-update.sh --source {source} {asp.id} functionally_complete_at "$(date +%Y-%m-%dT%H:%M:%S)"
Output: "▸ Functionally complete: {asp.id} '{asp.title}' — all non-recurring goals done, {scan.recurring_count} recurring continue"
run_aspiration_spark(goal.aspiration)
# SELF-GENERATED (g-357-82): origin `successor:{asp.id}`, never
# `user_directive`; needs supply_evidence citing {asp.id}. The supply gate
# refuses a successor restating the completed work; EMPTY is expected.
invoke /create-aspiration from-self --plan with:
    origin_signal: "successor:{asp.id}"
    replacement_context: "Aspiration '{asp.title}' is functionally complete (recurring goals continue as monitoring). Generate a NEW aspiration advancing the agent's purpose in a fresh direction, informed by its outcomes."
RETURN (should_archive = false, goals_added = 0)
```

## Phase 7.4: Intent-Satisfaction Pre-Gate

Rescues zombie aspirations: `motivation` achieved by completed goals, trailing
goals stuck on external blockers. Runs BEFORE the standard fully-complete gate.
The scan has already applied both trigger gates: every unfinished goal is
`blocked`, and every `blocked_since` is older than `phase_7_4_min_blocked_hours`
(read from `core/config/aspirations.yaml`, no default).

```
# LLM judgment: do the outcomes in scan.completed_goals collectively fulfill scan.motivation?
IF NOT met:
    Output: "▸ Phase 7.4: {asp.id} has {len(scan.superseded_goal_ids)} blocked goals but motivation not yet met by completed work — keeping active"
    RETURN (should_archive = false, goals_added = 0)

intent_block = {
    "evidence_goal_ids": [the completed goals that ARE the evidence; at least scan.min_evidence],
    "rationale": "<quotes at least one motivation token, >= 40 chars, maps evidence outcomes to the
                  motivation and says why the trailing blocked goals are moot>",
    "superseded_goal_ids": scan.superseded_goal_ids,
}
# The script validates evidence cardinality, quality, rationale length, token overlap
# and post-supersession closure.
Bash: aspirations-complete-intent.sh --source {source} {asp.id} <<'JSON'
{intent_block}
JSON
IF exit 0:
    Output: "▸ Phase 7.4: {asp.id} closed via intent satisfaction"
    PROCEED to Phase 7.5.9
ELSE:
    # Do NOT force. Surface for human review.
    Bash: pending-questions-add.sh --id pq-intent-close-{asp.id} --aspiration {asp.id} --default-action "Aspiration stays open" --question "Phase 7.4 could not intent-close {asp.id}: {stderr}. Tighten rationale, complete trailing goals, or confirm retirement?"
    RETURN (should_archive = false, goals_added = 0)
```

### Phase 7 (continued): Standard fully-complete gate

Route `review` is `aspiration_fully_complete`. Run `run_aspiration_spark(goal.aspiration)`, then Phase 7.5.

## Phase 7.5: Aspiration Completion Review

The scan has already swept every non-recurring goal: skipped/expired goals
(`abandoned_goal`), outcomes reading "not yet / partial / remaining / deferred /
TODO" on goals with no experience (`partial_completion`), and the Step 7.5.2
keyword families over experience summaries (a resolution word in the same
sentence cancels a hit). Each finding carries `proposed_title`, `priority` and
`origin_signal` per the skill's mapping, and live-store `dedup_hits` (any
status, g-115-6720). Exact title matches are already moved to `scan.duplicates`.

```
Output: "▸ Completion Review: {len(scan.findings)} finding(s), {len(scan.duplicates)} already covered"
goals_added_to_completing_asp = 0
```

### Step 7.5.2b: Needle / Motivation Fulfillment Check

```
IF scan.needle (g-357-86): the NEEDLE is the check: unmet → add the next goal toward it below,
  never archive on count; met → close via aspirations-complete.sh --needle-satisfied
  (else REFUSED: aspiration_needle_unmet).
ELSE judge scan.motivation against scan.completed_goals:
  FULFILLED: every claim addressed, no natural next steps remain.
  NOT FULFILLED: motivation broader than goals, or depth remains.
IF NOT fulfilled AND scan.followups_allowed:
    write 1-3 follow-up goals, each with origin_signal "parent_aspiration:{asp.id}"
    echo '<goal_json>' | aspirations-add-goal.sh --source {source} {asp.id}
    goals_added_to_completing_asp += count
```

### Steps 7.5.4-7.5.5: Judge and Route Findings

```
FOR EACH f in scan.findings:
    IF a dedup_hit already covers f (judge; the hits are candidates, not verdicts): skip
    IF f.content_path and the match is too thin to act on: Read it first
    goal_json = {title: f.proposed_title, priority: f.priority, origin_signal: f.origin_signal,
                 category: f.category, description: <from the finding>}
    # Route: A) fits this aspiration → add here; B) fits another → add there;
    #        C) new work → /create-aspiration with context
    echo '<goal_json>' | aspirations-add-goal.sh --source {source} <target_asp>
    IF target_asp == asp.id: goals_added_to_completing_asp += 1
```

### Steps 7.5.6-7.5.8: Notify, Journal, Archival Gate

```
IF new goals created:
    Notify the user about the completion review.
    (Check world/forged-skills.yaml for a skill whose triggers match
    "notify the user" and invoke it with:
      subject: "Aspiration Completion Review: {asp.title}"
      message: finding counts + goals added per aspiration + asp.id
    If no matching skill is registered, fall back to a `participants: [agent, user]`
    goal via aspirations-add-goal.sh. Never block completion review on
    notification failure.)
    Journal: "Completion Review" for {asp.id}: findings, duplicates, goals added per aspiration
IF goals_added_to_completing_asp > 0:
    Output: "▸ Completion Review: {asp.id} reopened with {N} new goal(s)"
```

### Step 7.5.9: Learning Emission (Intent-Satisfied Closures Only)

Runs ONLY after Phase 7.4 closed the aspiration via `aspirations-complete-intent.sh`.
The script reads the archived `intent_satisfaction` block, counts evidence and
superseded goals and their categories, and adds one `reasoning-bank-add.sh`
entry (type success, category meta-strategy, `applies_to: any`), so procedural
priors like "outcome-metric motivations need ~40% of planned goals" accumulate.

```
Bash: completion-review.sh emit-learning {asp.id} --source {source}
closed_by_intent = true
# Continue to Phase 7.7, never RETURN here: the 7.4 → 7.5.9 route must still
# reach the audit (guard-1843). Phase 7.6 has nothing to deepen on a closed aspiration.
```

## Phase 7.6: Maturity Check (with Trajectory Analysis)

The scan calls `aspiration-trajectory.sh` and returns
`scan.maturity_if_no_new_goals` (AVO-inspired: learning velocity informs the
decision, not session count alone). It applies only when
`goals_added_to_completing_asp == 0`; null means the trajectory read failed, so
do not archive this pass.

| `verdict` | Rule | Next |
|---|---|---|
| `deepen_velocity` | velocity > 0.5, scope not sprint | write 3-5 deeper goals, guided by `inflection_points` |
| `deepen_sessions` | `sessions_active` < scope minimum (sprint 1, project 2, initiative 4), not sprint | write 3-5 deeper goals (web search + tree consult) |
| `plateau_archive` | learning plateaued | archive |
| `archive` | none of the above | archive |

Add deeper goals with `aspirations-add-goal.sh --source {source} {asp.id}` and
count them into `goals_added_to_completing_asp`.

## Phase 7.7: Worker-Closure Sampling Audit (report-only)

```
Bash: py -3 core/scripts/worker-closure-audit.py --asp {asp.id} --source {source}
```

Samples this aspiration's worker closures (every HIGH + a deterministic fraction) and
appends AGREE / DISAGREE / REVIEW to `world/audit-reports/worker-closure-audit.jsonl`.
Never blocks archival. Route real findings through Steps 7.5.4-7.5.5. Position is
load-bearing — 7.4 jumps to 7.5.9 and would skip it (guard-1843).
Why: `core/config/rationale/worker-closure-audit.md`

## Archival Decision

```
IF closed_by_intent:   # Phase 7.4 already archived it
    RETURN (should_archive = true, goals_added = 0)
IF goals_added_to_completing_asp == 0:
    Bash: aspirations-complete.sh --source {source} <asp-id>
    invoke /create-aspiration from-self --plan
    RETURN (should_archive = true, goals_added = 0)
ELSE:
    RETURN (should_archive = false, goals_added = goals_added_to_completing_asp)
```

## Chaining

- **Called by**: `/aspirations` orchestrator (when aspiration fully completes)
- **Calls**: `completion-review.sh` (which calls `aspirations-read.sh`, `experience-read.sh`, `aspirations-query.sh`, `aspiration-trajectory.sh`, `reasoning-bank-add.sh`), `aspirations-update.sh`, `aspirations-complete-intent.sh`, `aspirations-add-goal.sh --source`, `aspirations-complete.sh --source`, `pending-questions-add.sh`, `/create-aspiration`, user notification
- **Reads**: Aspiration data (compact), experience entries, knowledge tree (for motivation check), trajectory data (for maturity gate)
- **Source routing**: All `aspirations-*.sh` calls receive `--source {source}` from the orchestrator input

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
The terminal action is the last tool call of the route taken: `aspirations-complete.sh`,
`aspirations-add-goal.sh`, or the Phase 7.7 audit. Never end with a text summary of the review.
