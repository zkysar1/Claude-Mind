<!-- Body of /reflect-on-outcome's Execution mode. Moved verbatim from .claude/skills/reflect-on-outcome/SKILL.md (LLM reduction, research item 43, 2026-12-18) so the other modes stop loading it. Read only when the skill runs with --on-execution. -->

## Mode: Execution Reflection (--on-execution)

Lightweight reflection on goal execution outcomes. Complements Phase 6.5 (immediate
learning) which handles guardrails and reasoning bank entries during spark checks.
This sub-skill handles what Phase 6.5 does NOT:

1. **Pattern signature** matching/creation from execution patterns
2. **Contradiction detection** against existing knowledge tree nodes
3. **Investigation goal creation** for findings that need follow-up
4. **Experience archival** of execution learning events

**Does NOT create guardrails or reasoning bank entries** — Phase 6.5 already owns those.
Clear separation: Phase 6.5 = create new artifacts (guardrails + rb),
this skill = cross-reference against institutional knowledge + schedule follow-up work.

## Step 0: Load Conventions

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

## Step 0.5: Notability Gate (Structural)

Four structural checks on the execution outcome. If NONE fire, RETURN immediately
with zero learning overhead. This gate keeps the step nearly free for routine goals.

```
signals = []

# 1. MISTAKE: execution had errors, retries, workarounds, or failed verification
IF execution had errors, required retries, used workarounds, or verification failed:
    signals.append("mistake")

# 2. SURPRISE: outcome differed from what the agent expected before executing
#    Compare: goal.verification.outcomes (expected) vs actual result
IF execution outcome materially differs from expected outcomes:
    signals.append("surprise")

# 3. RECURRING PATTERN: same procedure/condition seen in a different goal category
#    Check working memory + recent journal for similar outcomes across categories
IF execution involved a procedure or condition encountered in a DIFFERENT goal category:
    signals.append("recurring_pattern")

# 4. VERIFICATION_GAP: Phase 5 escalation flagged a missing negative check,
#    or goal involved code changes with no test execution.
#    Catches "subtly wrong" outcomes invisible to signals 1-3.
IF goal completed AND goal.verification.checks is empty:
    Bash: wm-read.sh sensory_buffer --json
    IF sensory_buffer contains verification_gap entry for this goal.id:
        signals.append("verification_gap")
    ELIF goal execution involved code edits (Edit/Write to source files) but no test command was run:
        signals.append("verification_gap")

IF len(signals) == 0:
    Bash: echo "▸ Exec reflection: No notable execution signals — skipped"
    RETURN
```

## Step 0.75: Depth Calibration

Rationale (WHY calibrate every notable outcome and write advisory): `core/config/rationale/reflect-on-outcome.md`

```
Bash: bash core/scripts/depth-calibration.sh --goal {goal.id} --outcome-class {outcome_class}   → cal
# Estimate off the goal, time from the diary; cal.notes: what is missing.
# Mismatch: meta/depth-calibration.jsonl (cal.logged).
# Exit 3, or another agent's goal (no --goal: your queue may hold that id): printf '%s' '{goal_id,category,estimated_depth,estimated_seconds,outcome_class,actual_seconds}' (fields in hand) | bash core/scripts/depth-calibration.sh → cal
Bash: echo "▸ Depth calibration: {cal.verdict} for {goal.id} ({cal.estimated} → {cal.actual})"
```

## Step 1: Pattern Signature Check

Record outcomes for matched signatures; create new ones for recurring patterns.

```
Bash: pattern-signatures-read.sh --active --category {goal.category}   # exit 1: read failed, skip Step 1
# No match, [] included: before 1b scan --summary for a related category's; read it by --id.

# 1a. MATCH: Does this execution match a signature?
matched = false
FOR EACH signature:
    IF execution conditions align with signature.conditions:

        IF execution succeeded (goal completed, verification passed):
            bash core/scripts/pattern-signatures-record-outcome.sh {sig-id} CONFIRMED
        ELSE:
            bash core/scripts/pattern-signatures-record-outcome.sh {sig-id} CORRECTED

        IF "surprise" in signals:
            # Add separation marker — what made this case different from expectation
            separation_marker = extract distinguishing factor from execution context
            bash core/scripts/pattern-signatures-update-field.sh {sig-id} separation_markers '<appended JSON>'
            Log: "EXEC PATTERN MATCH: {sig-id} — new separation marker: {marker}"

        matched = true
        BREAK

# 1b. NEW: Create a new pattern signature for recurring execution patterns
IF NOT matched AND "recurring_pattern" in signals:
    # Check if same procedure/mistake has occurred 2+ times
    # (check working memory recent_outcomes + journal for similar execution patterns)
    Bash: wm-read.sh active_context --json  # recent outcomes are part of active_context
    IF similar_execution_count >= 2:
        echo '<JSON>' | bash core/scripts/pattern-signatures-add.sh
        # `id` and `created` are auto-set by the script — omit both;
        # capture the assigned id from stdout's full record JSON.
        # JSON: {
        #   name: descriptive name,
        #   description: the recurring pattern,
        #   conditions: [conditions from execution context],
        #   expected_outcome: what typically happens,
        #   category: goal.category, status: "active",
        #   source: "execution-reflection",
        #   source_goals: [goal.id, prior similar goal IDs]
        # }
        Log: "NEW EXEC PATTERN: {name} (sig from stdout) — discovered from {goal.id}"
```

## Step 2: Contradiction Detection

Compare execution outcome against the target tree node's content. Fix contradictions
inline when possible, flag for investigation when not.

```
IF "surprise" in signals OR "mistake" in signals:
    # The node registered for this goal's category (none: skip; never text-match the label)
    found=$(bash core/scripts/category-resolve.sh --label "{goal.category}")
    IF found.answer == "node":
        node = {key: found.tree_node, file: found.file}
        Read node.file

        # Compare execution outcome against node's "Key Insights" section
        IF execution outcome CONTRADICTS a specific insight in the node:
            IF contradiction is simple (can be corrected in 1-2 sentences):
                # Fix inline — Edit the contradicted insight
                Edit node.file: replace or annotate the contradicted insight
                # T21 PostToolUse hook auto-syncs last_updated to _tree.yaml
                # on every Edit; last_update_trigger lives in .md FM.
                Edit node.file front matter: last_update_trigger: {type: "execution-contradiction"}
                Log: "EXEC CONTRADICTION FIXED: {node.key} — insight updated after {goal.id}"
            ELSE:
                # Too complex for inline fix — flag for Step 3 investigation goal
                contradiction_for_investigation = {
                    node_key: node.key,
                    old_insight: the contradicted text,
                    new_evidence: execution outcome,
                    reason: why it can't be fixed inline
                }

            # Log transition if fundamental (not minor refinement)
            IF contradiction is fundamental:
                Append transition entry to the reasoning bank or outcome ledger:
                    entity: node.key
                    from: "old insight summary"
                    to: "corrected insight summary"
                    evidence: "goal {goal.id} execution outcome"
                    status: "detected"
                    date: today

        ELIF execution outcome REFINES understanding (not contradiction):
            # Extract precision from refinement before compressing
            # See core/config/conventions/precision-encoding.md for extraction heuristics
            IF refinement contains exact values (numbers, thresholds, code refs, formulas):
                Append to node "## Verified Values" section (create if missing):
                  - **{label}**: `{value}` {unit} — {context}
            Edit node.file: append 1-2 sentence qualitative refinement to Key Insights
            # T21 PostToolUse hook auto-syncs last_updated to _tree.yaml.
            Edit node.file front matter: last_update_trigger: {type: "execution-refinement"}
            Log: "EXEC REFINEMENT: {node.key} — insight refined after {goal.id}"
```

## Step 3: Investigation Goal Creation

When a finding can't be fully resolved now, create a goal for later follow-up
using the three cognitive primitives. This turns in-the-moment observations into
scheduled work.

```
goals_to_create = []

# 3a. Contradiction too deep to fix inline (from Step 2)
IF contradiction_for_investigation exists:
    goals_to_create.append({
        title: "Investigate: {node.key} contradicts {goal.id} execution outcome",
        priority: "MEDIUM",
        type: "investigate",
        description: "Tree node {node.key} states: '{old_insight}'\n\n"
                     "But goal {goal.id} execution showed: '{new_evidence}'\n\n"
                     "Needs deeper analysis to determine which is correct and why."
    })

# 3b. Recurring pattern needs root cause analysis
IF "recurring_pattern" in signals AND similar_execution_count >= 3:
    # Pattern has been seen 3+ times — warrants investigation beyond just a signature
    goals_to_create.append({
        title: "Investigate: why {pattern_description} keeps recurring",
        priority: "MEDIUM",
        type: "investigate",
        description: "Pattern seen {count} times across goals: {goal_ids}.\n\n"
                     "Root cause analysis needed — is this a systemic issue?"
    })

# 3c. Mistake reveals broader systemic issue
IF "mistake" in signals:
    # Check if the mistake class has occurred before (search journal + experience)
    IF same_mistake_class_count >= 2:
        goals_to_create.append({
            title: "Unblock: systemic {mistake_class} across {category}",
            priority: "HIGH",
            type: "unblock",
            description: "Same mistake class occurred {count} times.\n\n"
                         "Latest: {goal.id}. Previous: {prior_goal_ids}.\n\n"
                         "Systemic fix needed — guardrail alone is insufficient."
        })

# 3d. Execution reveals improvement opportunity
IF execution revealed a technique, shortcut, or optimization that could benefit
   other goals or categories:
    goals_to_create.append({
        title: "Idea: {improvement_description}",
        priority: "MEDIUM",
        type: "idea",
        description: "During {goal.id}, discovered: {improvement_details}.\n\n"
                     "Could benefit: {benefiting_categories_or_goals}."
    })

# ── Create goals with dedup guard ─────────────────────────────────
IF len(goals_to_create) > 0:
    parent_asp = goal's parent aspiration

    FOR EACH new_goal in goals_to_create:
        # Dedup: live store, any status; not the bounded compact summary (g-115-6720)
        Bash: aspirations-query.sh --title-contains "<2-3 tokens of new_goal.title>"
        Bash: the same query with --description-contains "<differently worded tokens>"
        IF either returns a goal covering the same work:
            Output: "▸ Exec reflection: {new_goal.type} goal already exists — skipped"
            continue

        goal_json = {
            title: new_goal.title,
            status: "pending",
            priority: new_goal.priority,
            skill: null,
            participants: ["agent"],
            category: goal.category,
            description: new_goal.description + "\n\nDiscovered by: Step 8.75 Execution Reflection",
            verification: {
                outcomes: ["Investigation complete — finding resolved or documented with reasoning"],
                checks: []
            },
            discovered_by: goal.id,
            discovery_type: new_goal.type,
            # origin_signal: execution-reflection maps type → prefix.
            #   investigate → "investigate:{goal.id}"
            #   unblock     → "unblock:{goal.id}"
            #   idea        → "idea:{goal.id}"
            origin_signal: "{new_goal.type}:{goal.id}"
        }
        target_asp = parent_asp  # Route to same aspiration as source goal
        echo '<goal_json>' | bash core/scripts/aspirations-add-goal.sh <target_asp>
        Output: "▸ Exec reflection: Created '{new_goal.title}' in {target_asp}"

    goals_created_count = number of goals actually created (not skipped)
```

## Step 4: Experience Archival

If any learning occurred in Steps 1-3, archive it as an experience record, then write the journal entry (Step 5).

```
IF matched OR new signature created OR contradiction handled OR goals_created_count > 0:
    # Writes agents/<agent>/experience/exp-exec-{goal.id}.md FIRST (the add refuses a missing file or a
    # temp/ path, guard-1373), then experience-add.sh, then Step 5's row. Never overwrites an existing file.
    echo '{"title":"{goal.title}","category":"{goal.category}","signals":[...],"pattern":"{matched/created sig-id or none}","contradiction":"{fixed node.key / flagged / none}","goals_created":["{titles}"],"takeaway":"{one-liner}","tree_nodes_related":["{node.key}"]}' | bash core/scripts/exec-reflection-record.sh --goal {goal.id}
ELSE:   # no learning: the journal row only, "Experience: none — no learning occurred"
    echo '{"title":"{goal.title}","signals":[...]}' | bash core/scripts/exec-reflection-record.sh --goal {goal.id} --no-experience
```

## Step 5: Journal Entry

The call above writes it through `journal-append.sh --entry-kind reflection` (the journal's single writer, which
resolves today's session and indexes before the row, guard-422): Summary "Execution reflection: {goal.title}", then
Signals, Pattern, Contradiction, Goals created and Experience lines.

