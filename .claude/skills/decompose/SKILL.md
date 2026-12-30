---
name: decompose
description: "Performs HTN (Hierarchical Task Network) decomposition: breaks a compound goal into a sequence of primitive, directly-executable sub-goals. Use whenever a selected goal is too abstract or multi-step to execute as-is (selector or Phase 4 flags it as compound), the user says \"break down this goal\", or /aspirations-execute encounters a goal whose primary action would span multiple atomic operations. Produces child goals linked back to the parent."
user-invocable: false
triggers:
  - "/decompose"
parameters:
  - name: goal_id
    description: "Goal ID to decompose (e.g., g-001-01)"
    required: true
execution_history:
  total_invocations: 0
  outcome_tracking:
    successful: 0
    unsuccessful: 0
    success_rate: 0.0
  last_invocation: null
  known_pitfalls: []
  reconsolidation_trigger: "After 10 invocations with declining success rate, trigger skill review"
conventions: [aspirations, goal-schemas, tree-retrieval, pipeline]
minimum_mode: assistant
companion_scripts: [core/scripts/decompose-prep.sh]
revision_id: "skill-bootstrap-decompose-b06641"
previous_revision_id: null
---

# /decompose — Hierarchical Task Network Goal Decomposition

Breaks compound goals into primitive, executable sub-goals using a recursive HTN-inspired algorithm. Called automatically by `/aspirations` during the execution loop, or manually for planning.

## Parameters

- `goal_id` (required) — The goal ID to decompose (e.g., `g-003-01`)
- `--dry-run` — Show decomposition plan without writing changes
- `--max-depth N` — Override max decomposition depth (default: 4)

## Step 0: Load Conventions

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

## Step 1: Load Goal Context

```
Bash: decompose-prep.sh {goal_id} --source {goal.source}
# One JSON object, so the whole aspirations-read.sh --active dump never enters
# context. The script reads aspirations-read.sh --active, finds the goal, and
# falls back to a per-id read of the goal's aspiration (aspirations-read.sh --id
# <asp-id>, the asp-id from the goal-id prefix: g-336-04 -> asp-336) when that
# aspiration is not active: --active filters to status==active (g-115-2604), so
# a goal or child parked in a PAUSED aspiration is invisible to the dump.
# Returns: goal, aspiration, route, children, live_children, dependents,
# context_reads, context_needed, signals, failures (exit 1 on a read failure).
IF route == "not_found": the goal id is wrong or the goal is archived. Say so in a
    terminal Bash echo and RETURN.
Read any files listed in context_needed.
```

## Step 1.5: Idempotency Check (fast exit for already-decomposed goals)

Re-decomposing a goal decomposed in a prior session would duplicate work. The
script already decided it. Children are the goals whose parent_goal is this
goal, or, with no parent_goal, whose origin_signal is exactly
"decomposition:<goal-id>"; live means pending, in-progress or blocked.

```
IF route == "noop_live_children":
    # No-op — prior decomposition is intact and children are actionable.
    # Emit a terminal Bash call and RETURN. Do NOT output any text,
    # insight block, table, or summary paragraph after this call.
    # Return-protocol rule (.claude/rules/return-protocol.md): text after
    # the final Bash kills the autonomous session.
    Bash: echo "{noop_line}"
    RETURN
# route == "redecompose": decomposed, but every child is terminal
# (completed/expired/skipped) — fall through to Step 2 for fresh primitiveness
# evaluation; the parent may warrant re-decomposition under new constraints.
# route == "evaluate": not yet decomposed — go on to Step 2.
```

## Step 2: Primitiveness Test

A goal is **primitive** (does NOT need decomposition) if ALL four criteria are met:

1. **Single actor**: Only one agent (Claude) or one user action needed
2. **Single session**: Can be completed in one session/invocation
3. **Clear completion**: Has a machine-checkable `verification` field (or legacy `desiredEndState`/`completion_check`)
4. **Concrete output**: Produces a specific artifact (file, record, index update)

Facts from Step 1's `signals` (never a verdict): `has_verification` (criterion 3),
`participants` (criterion 1), `blocked_by_open` (Sub-Goal Generation Rule 6: no
speculative decomposition of a goal still blocked). `title_has_and` and
`vague_verbs` say "look closer", never "split". The judgment on each criterion is yours.

```
IF ALL four met → goal is primitive:
    # Terminal Bash per .claude/rules/return-protocol.md — no text output
    # may follow this call. Naming the satisfied criteria makes the no-op
    # diagnosable from the execution diary without re-reading the goal.
    Bash: echo "decompose no-op — g-{id} is primitive (criteria met: single-actor, single-session, clear-completion, concrete-output)"
    RETURN
```

## Step 3: Compound Detection Test

Many steps do not make a goal compound. Reading the state first, choosing an approach, using
several skills, the test, the read, the merge, the live check and the write-up are steps of one
goal, and its holder does them in order. An unclear end is a reason to write the goal's
`verification`, not to split it.

A goal IS compound only when ONE holder cannot carry it to its end:

1. **Two or more results**: somebody can use or check each of them without the others
2. **More than one session**: and a part of it is worth having before the rest
3. **Something it must wait for**: a part needs another agent, a machine, a person or a later date

If ANY → compound → proceed to decomposition. If none → the goal is primitive: take the Step 2
return.

## Step 3.5: Domain Retrieval

Load domain context for the compound goal's category before decomposing.

```
IF goal.category exists and != "uncategorized":
    Bash: retrieve.sh --category {goal.category} --depth shallow
    # Provides reasoning bank entries about past decomposition patterns,
    # guardrails for this domain, and tree node summaries.
    # Use to inform sub-goal generation and skill assignment.
```

## Step 4: Context Selection

Before decomposing, load the minimum context needed. Step 1's `context_reads` lists the rows of this table whose keywords appear in the goal's title or description, with their reads; load those, and add a row by judgment when the goal's wording misses a keyword it plainly means:

| Keyword Pattern | Files to Read |
|---|---|
| discover, explore, find | `pipeline-read.sh --counts`, `world/knowledge/tree/_tree.yaml` |
| evaluate, score, predict | `core/config/profile.yaml` (evaluation framework), `pipeline-read.sh --stage discovered` |
| research, learn, document | `world/knowledge/tree/_tree.yaml` |
| review, accuracy, resolve | `pipeline-read.sh --stage active`, `pipeline-read.sh --stage resolved` AND `pipeline-read.sh --stage archived` (BOTH — `resolved` alone is a survivorship filter, ~10% of the store; g-115-4866) |
| reflect, pattern, learn | `world/knowledge/patterns/`, `agents/<agent>/journal/` (most recent) |
| evolve, strategy, adjust | `aspirations-read.sh --active`, `meta/meta-knowledge/_index.yaml` |

Only read what's needed — minimize context window usage.

## Step 5: Recursive Decomposition

```
function decompose(goal, depth=0):
    if depth >= MAX_DEPTH (4):
        return [goal]  # safety valve — stop recursing (caller inspects result; if top-level
                       # returned unchanged single-element list, Step 5.5 flags it for human review)

    if is_primitive(goal):
        return [goal]  # base case

    # Generate 3-5 sub-goals that TOGETHER achieve the parent goal
    sub_goals = generate_sub_goals(goal)

    # The model writes each sub-goal's content: title, description, category,
    #   skill = infer_skill(sg), and the unified verification field
    #   {outcomes: [infer_end_state(sg)], checks: [infer_completion_check(sg)],
    #    preconditions: [infer_preconditions(sg)]}
    #   (participants only when a user action is needed; blocked_by only to
    #   override the sequential chain). HARDENING (g-115-2786 / rb-4371): a
    #   {type:goal_completed_after} precondition MUST carry after_ref, or express
    #   the dependency via blocked_by -- a bare one perma-blocks the sub-goal.
    # One command stamps the rest: id "{parent_id}-{letter}" (g-003-01-a, ...),
    # depth, parent_goal, participants [agent] by default, status pending,
    # origin_signal "decomposition:<parent_goal_id>" (REQUIRED -- the
    # origin-signal gate rejects unsigned goals at aspirations-add-goal.sh), the
    # three streak counters at 0 (no scheduleType: the allowlist refuses it),
    # blocked_by on the previous sibling with --sequential, and
    # closes_knowledge_debt from working-memory knowledge_debt[] (anti-pattern 2;
    # goal-schemas.md "Knowledge-Debt Closure Field"). It refuses more than 5
    # sub-goals, a missing skill, empty verification, or a bare
    # goal_completed_after (exit 1: fix and re-run).
    echo '<sub_goals JSON>' | Bash: bash core/scripts/decompose-stamp.sh --parent {goal.id} --depth {depth + 1} [--sequential]
    result = []
    for sg in stamped:
        # Recurse
        result.extend(decompose(sg, depth + 1))

    return result
```

### Sub-Goal Generation Rules

1. **As few sub-goals as reach the parent's end, 5 at most per pass** — if more are needed, the parent needs splitting first
2. **Each sub-goal is a result, never a step** — its test, read, merge and write-up are its own outcomes
3. **Sub-goals must be ordered** — set `blocked_by` for sequential dependencies
4. **Each sub-goal needs a `verification` field** — outcomes (human-readable) + checks (machine-verifiable)
5. **Preserve the parent goal's intent** — sub-goals must collectively achieve the parent
6. **No speculative decomposition** — don't decompose goals that are blocked by unresolved dependencies

### Skill Inference Table

| Sub-goal pattern | Skill |
|---|---|
| Research/learn/document a topic | `/research-topic` |
| Discover/explore/find opportunities | `/research-topic` or domain-specific forged skill |
| Evaluate/score/assess a hypothesis | Domain-specific forged skill or manual evaluation |
| Review/check/resolve hypotheses | `/review-hypotheses` |
| Form/test/verify a hypothesis | `/review-hypotheses --hypothesis <id>` |
| Reflect/extract patterns/learn from outcomes | `/reflect` |
| Further decompose a complex sub-goal | `/decompose` (recursive) |
| Update strategy/evolve aspirations | `/aspirations evolve` |
| Execute/run/build/create an artifact | Forged skill with Bash, or direct goal with tools_used |
| Fetch/call/query an API endpoint | Forged skill with WebFetch, or `/research-topic` |
| Generate/produce/export a report | Direct goal with Write tool |
| Analyze/process/transform data | Direct goal with Bash (scripts) |

### Skill Inference Refinement (Relation Graph)

After the static Skill Inference Table lookup, refine skill assignment using the
skill relation graph (`core/config/skill-relations.yaml` + `world/skill-relations.yaml`):

```
IF sg.skill is null OR confidence is low:
    # Check compose_with chain from parent goal's skill
    Bash: skill-relations.sh read --composable {parent_goal.skill}
    composable_skills = parse JSON output
    IF any composable skill's description matches sg's pattern:
        sg.skill = matched_composable_skill

IF sg.skill is set:
    # A similar_to skill whose evaluated overall beats this one by > 0.15 (unevaluated = no evidence)
    Bash: skill-substitute.sh --skill {sg.skill}
    IF substitute is not null:
        Log: "SKILL ROUTING: Substituted {substitute} for {sg.skill} (quality delta +{delta})"
        sg.skill = substitute
```

### Verification Inference

For each sub-goal, infer the `verification` field using these patterns:

| Output type | verification.outcomes | verification.checks |
|---|---|---|
| Knowledge article | "Article exists at {path} with {topic} content" | `{type: file_check, target: "{path}", condition: "exists"}` |
| Pipeline records | "Pipeline has {N}+ records in {stage}" | `{type: pipeline_count, stage: "{stage}", min: N}` |
| Journal entry | "Journal entry for {date} documents {topic}" | `{type: file_check, target: "agents/<agent>/journal/{path}", condition: "exists"}` |
| Config update | "Config field {field} set to {value}" | `{type: config_check, file: "{path}", field: "{field}", value: "{val}"}` |
| Pattern identified | "Pattern documented in patterns article" | `{type: file_check, target: "world/knowledge/patterns/...", condition: "updated"}` |
| Script/code artifact | "File {path} exists and is functional" | `{type: file_check, target: "{path}", condition: "exists"}` |
| Hypothesis resolved | "Hypothesis {id} has outcome" | `{type: pipeline_check, id: "{id}", field: "outcome", not_null: true}` |

### Step 5.5: Post-Decomposition Empty-Result Guard

After Step 5's recursive decomposition completes, verify it actually produced
new sub-goals. If the top-level call returned `[goal]` unchanged — caused by
max-depth safety valve firing at depth 0, or by no sub-goals being generated —
fall through WITHOUT running Step 6 (which would rewrite the aspiration with
no new children and potentially corrupt state).

```
IF decompose() returned [goal] unchanged (single-element list containing only the input):
    # Safety valve fired at top level OR sub-goal generation produced nothing.
    # Either is a skill-level failure, not silently-correct behavior. Log it
    # and emit terminal Bash — do NOT write changes via aspirations-update.sh.
    Bash: echo "decompose safety — g-{id} recursion produced no new sub-goals (max_depth={MAX_DEPTH}, initial_depth=0). Flagged for human review. No aspiration changes written."
    # TERMINAL BASH per .claude/rules/return-protocol.md — no text output may follow.
    RETURN
```

### Step 5.6: PDDL Symbolic-Plan Constraint (optional overlay; LLM tree retained as R3 fallback)

If this world ships a PDDL decomposition-planning overlay, obtain a VALIDATED
symbolic plan for the goal's decomposition SHAPE and use it to constrain the
Step-5 LLM tree's leaves. The Step-5 LLM tree is the R3 fallback and is ALWAYS
retained — the symbolic plan CONSTRAINS it, it does not replace it. This is the
GO-path completion of the /decompose planning capstone (spike → per-shape
domains → this wiring).

The capability is a **world overlay**: the routing map and STRIPS domains live
in `world/conventions/pddl-domain/` (`shape-map.json` + `mind-decompose-*.pddl`
+ `validate_plan_generic.py`). The core helper carries no domain terms; when no
overlay exists (a fresh world) or the goal's shape is unmapped, it returns
`applicable=false` and this step is a no-op — pure-LLM decomposition stands.

SCOPE: this is the framework's own `/decompose` ONLY. Do NOT invoke or touch any
domain-specific behavior planners (e.g. a separate htn/astar/dual
behavior-planning track) — those are out of scope and carry their own goals.

```
# One fail-open call. The helper resolves the world overlay itself and re-runs
# the planner only when a cached plan is missing/stale. Exit code is ALWAYS 0 —
# branch on the JSON content, never the exit code (rb-2207: the plan is
# independently re-validated inside the helper; trust `valid`, not "pyperplan
# returned").
Bash: py -3 core/scripts/decompose-pddl-plan.py \
        --category "{goal.category}" \
        --verb "{goal.skill or the goal's primary decomposition verb}" \
        --title "{goal.title}" \
        --goal-id "{goal.id}"
plan = parse JSON stdout

IF plan.applicable == false:
    # No overlay, or shape unmapped. The Step-5 LLM tree IS the decomposition (R3).
    Log: "decompose: PDDL constraint N/A ({plan.reason}) — pure-LLM tree retained"
    # fall through to Companion Hypothesis Generation / Step 6 unchanged.

ELIF plan.applicable == true AND plan.solvable == true:
    # The shape's decomposition is symbolically solvable AND the plan was
    # independently re-validated (plan.valid). plan.plan is the canonical
    # primitive ORDERING for this shape. CONSTRAIN the Step-5 sub-goals to it:
    #   - Re-order / set blocked_by so the generated sub-goals' sequence and
    #     dependencies follow plan.plan's primitive order (the validated DAG).
    #   - A generated leaf with no counterpart primitive is KEPT (the LLM tree
    #     is richer than the skeleton). A primitive with no generated leaf is a
    #     COVERAGE GAP — add a sub-goal covering it so the decomposition is
    #     complete against the validated plan.
    #   - Carry the plan (shape, plan steps, valid, plan_length, source
    #     "decompose-pddl-plan g-306-54") into Step 6.4's progress_note line.
    #     Not a `pddl_plan` field: the goal-field allowlist refuses it.
    Log: "decompose: PDDL plan ({plan.shape}, {plan.plan_length} steps, valid={plan.valid}) constrains tree leaves"

ELIF plan.applicable == true AND plan.solvable == false:
    # The shape maps to a domain but has NO valid symbolic plan (structural
    # decomposition problem). File a blocker inline — the goal cannot be cleanly
    # decomposed under its shape. The Step-5 LLM tree is STILL retained as the R3
    # fallback (do NOT discard it); the blocker flags the structural concern for
    # review while the LLM decomposition proceeds.
    invoke CREATE_BLOCKER(
        affected_skill="/decompose",
        issue="g-{goal.id} shape '{plan.shape}' is symbolically UNSOLVABLE: {plan.blocker_reason}",
        ... per the CREATE_BLOCKER protocol in aspirations-execute)
    Log: "decompose: PDDL UNSOLVABLE for {plan.shape} — blocker filed; LLM tree retained as R3"
```

### Companion Hypothesis Generation

When decomposing a goal, check: does this goal's work naturally produce a testable prediction?

If yes, create a companion hypothesis goal alongside the sub-goals:
1. Create pipeline record: the formation JSON of `core/config/spark-handlers/sq-009.md` steps 1-2
   (the script sets `id` from `slug`, `stage` and `formed_date`; you give `title`, `horizon`,
   `type`, `confidence`, `position`, `category` and the active-stage contract; no `experience`).
2. Form it with that handler's `hypothesis-form.sh` call, adding `--blocked-by <prerequisite
   sub-goal IDs>` (the work that informs the prediction), `--origin "idea:decompose-hypothesis-<slug>"`
   and `--no-spark-log`. It adds the record, the goal and the move to active.
3. This is optional — only create when a genuine testable prediction exists. Do not force hypotheses.

### Step 5.7: Children Carry The Parent

The children must together deliver what the parent promised. Check it before anything is written:

```
Bash: bash core/scripts/aspiration-plan-check.sh --children --output human <<'JSON'
{"parent": <the parent goal>, "children": [<each child as it will be filed>]}
JSON
# rc 0 = every outcome of the parent is carried, and every child has an outcome of its own
# rc 3 = the output names each outcome no child carries, and each child without an outcome
# any other rc = the check did not run. That is never a pass and never a finding: fix the call and re-run.
IF rc == 3:
    Write the missing outcome on the child that delivers it, or add the child that was forgotten. Re-run.
    The wording differs but a child does deliver it: add "carried_by": {"<n>": "<child title start>"}.
    The parent's outcome is no longer wanted: add "withdrawn": {"<n>": "<why>"}.
    # <n> is the 1-based position of that outcome in the parent's verification.outcomes.
Keep the last line of the output (it starts PLAN-CHECK:) and each withdrawn reason for Step 6.4.
```

## Step 6: Write Decomposition

```
1. File each sub-goal under the aspiration — one call per sub-goal. The daemon
   appends to the goals array AND recomputes progress.total_goals automatically.
   Pass --override-duplication on EACH child. WHY: decomposition children
   legitimately overlap their parent AND their already-filed siblings (all share
   the parent's vocabulary + the "decomposition:<parent>" origin_signal). The
   goal-duplication gate's Strategy-1 (origin_signal exact-match) already exempts
   them, and _lineage_relation demotes a child-vs-PARENT structural overlap — but
   Strategy-2 (structural keyword/file overlap) still HARD-BLOCKS a child against
   its already-filed SIBLINGS (g-115-1446 deliberately keeps Strategy-2 firing on
   siblings as the only backstop against a decompose emitting two IDENTICAL
   children; _lineage_relation has no decomposition-sibling case). So the 2nd+
   child of every multi-child decomposition trips structural_overlap and needs the
   override (observed: g-115-2688-a/b/c each needed it — g-115-2702; note the
   symptom reads "overlap with pending PARENT" but the real blocker is the
   siblings). Passing it consciously here IS the review g-115-1446 intends —
   /decompose KNOWS these are distinct deliverables of one parent — and the
   override is audit-logged to world/telemetry/goal-duplication-overrides-<date>.jsonl with the
   justification, so a genuinely-duplicate child still surfaces there for review:
   echo '<sub-goal-json>' | bash core/scripts/aspirations-add-goal.sh <aspiration-id> --source {goal.source} --override-duplication "decomposition child of <parent-goal-id> — distinct deliverable that legitimately shares parent+sibling vocabulary; structural_overlap expected (g-115-1446 backstop preserved via this audit-logged override; g-115-2702)"
2. Re-point the parent's dependents FIRST. goal-selector.py counts a
   `decomposed` goal as done, so any goal with the parent in blocked_by
   unblocks the moment step 3 lands, before any child has run. Step 1's
   `dependents` lists those goals (blocked_by contains <parent-goal-id>); set each one's blocked_by
   to the child that delivers what it waits on, then read it back (guard-4868):
   Bash: aspirations-update-goal.sh --source {goal.source} <dependent-id> blocked_by '["<child-id>"]'
   Step 3's write backstops a skipped re-point (g-115-10977): it re-points any
   remaining same-store dependent at the LAST child(ren), and refuses when such a
   dependent exists but no child carries parent_goal=<parent-goal-id>. Choosing
   the precise child is still yours.
3. Mark the parent goal decomposed (goal-level field-merge):
   Bash: aspirations-update-goal.sh <parent-goal-id> status decomposed --source {goal.source}
4. Record the children on the parent's own record. The children already carry
   parent_goal, and the goal-field allowlist (core/scripts/_goal_fields.py)
   refuses `decomposed_into`, so append one line naming the child ids (plus the
   Step 5.6 plan when it applied, and the Step 5.7 PLAN-CHECK line with each withdrawn
   reason) to progress_note. The line must not start
   with `{` or `[`:
   Bash: printf '%s\n' "Decomposed into <child-ids> ..." | bash core/scripts/goal-field-append.sh --source {goal.source} <parent-goal-id> progress_note DECOMPOSED-<date>-<agent> --value-stdin
   # --source = the parent goal's queue from selector output (Source Routing
   # Protocol rules 1-2: propagate to every call; children go to the parent's queue)
5. Update _index files if needed
6. Notify the user about the decomposition.
   (Check world/forged-skills.yaml for a skill whose triggers match
   "notify the user" and invoke it with:
     subject: "Aspiration Updated: <asp-title>"
     message: "Aspiration updated: <asp-id>: <asp-title>. Decomposed <parent-goal> into <N> sub-goals: <sub-goal-titles>"
   If no matching skill is registered, fall back to a `participants: [agent, user]`
   goal via aspirations-add-goal.sh. Never block decomposition on notification failure.)
Bash: echo "decompose phase documented"
```

**All invocations**: Execute immediately, no approval needed. Show decomposition in report output.

## Step 7: Report

Output:
```
## Decomposition: {goal.id} — {goal.title}

Primitiveness: COMPOUND (failed criteria: {list})
Depth: {depth}
Sub-goals generated: {count}

| # | ID | Title | Skill | Depends On |
|---|---|---|---|---|
| 1 | g-003-01-a | ... | /research-topic | — |
| 2 | g-003-01-b | ... | /review-hypotheses | g-003-01-a |

Next: Execute first unblocked sub-goal via /aspirations next
```

## Guardrails

- **Max depth 4** — if decomposition reaches depth 4 without primitives, flag for human review
- **Max 5 sub-goals per pass** — forces appropriate granularity
- **No speculative decomposition** — only decompose goals whose dependencies are resolved
- **Auto-decompose always** — execute immediately in all contexts, no approval gates
- **Preserve parent intent** — sub-goals must collectively achieve what the parent described
- **Every sub-goal gets a skill** — if you can't assign a skill, the sub-goal is too vague

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.

This skill has **four exit paths**, each with its own terminal Bash call. No path
may end with text output, summary paragraph, insight block, or table after its
final Bash call — that kills the autonomous session (incident 2026-04-22 alpha
session-56: /decompose no-op emitted terminal Bash, then appended a summary
paragraph, and the aspirations loop never re-entered).

| Exit path | Where | Terminal Bash |
|---|---|---|
| Already-decomposed no-op | Step 1.5 | `echo "decompose no-op — g-{id} already decomposed..."` |
| Primitive no-op | Step 2 | `echo "decompose no-op — g-{id} is primitive..."` |
| Empty-result safety valve | Step 5.5 | `echo "decompose safety — g-{id} recursion produced no new sub-goals..."` |
| Normal completion | Step 6 (main path) → Step 7 output → final `Bash: echo "decompose phase documented"` | see Step 6 line 256 |

After ANY of the four terminal Bash calls: **no text output of any kind**. No
"Decomposition: ..." table, no "Next: ..." hint, no "✶ Insight" block. Whatever
needs to be said to the orchestrator or the user goes INTO the echo string
before the Bash call, not into text after it.
