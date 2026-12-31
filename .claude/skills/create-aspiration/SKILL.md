---
name: create-aspiration
description: "Creates new aspirations, which are multi-goal projects: from-user (parse user text) and from-self (autonomous gap-driven, optionally --plan for research-backed deliberation). Use when the user says 'create an aspiration', 'add a project' or 'start a new effort', or when a loop phase asks for one. NOT for a thought, a finding or a follow-up met while working: that is a note on the goal it is about, or one parked goal (primitive-goal-file.sh idea|investigate), never an aspiration. Writes to aspirations.jsonl via aspirations-add.sh."
user-invocable: false
triggers: [aspiration, create-aspiration, aspiration-planning, new-aspiration, aspiration-generation, tactical-aspiration]
conventions: [aspirations, goal-schemas, tree-retrieval]
minimum_mode: assistant
revision_id: "skill-bootstrap-create-aspiration-0db17c"
previous_revision_id: null
---

# /create-aspiration — Self-Driven Aspiration Creation

Creates aspirations aligned with the agent's Self (core purpose). Two modes:

- **from-user**: Parse user's natural language into aspirations + goals
- **from-self**: Autonomous generation — "Given Self and current state, what's needed?"
  - **`--plan`**: Full planning cycle: introspective scan + Self-grounded web research + structured deliberation

An observation met while working is not an aspiration. If it is about a goal that exists, put it
on that goal (`goal-field-append.sh`). Else it is one parked goal: `primitive-goal-file.sh
idea|investigate --asp <asp> --trigger <goal> --text "..."`. (A third mode opened an aspiration
for each one. It was removed on 2026-12-26: its 16 aspirations had grown to 71 goals.)

## Invocation Patterns

| Call Pattern | Behavior |
|-------------|----------|
| `from-self` (default) | 5-phase introspective scan (A, A.5, B, C, D). |
| `from-self --plan` | Full planning cycle: introspective scan + Self-grounded web research + structured deliberation |
| `from-self` with context params | Context is available — the LLM decides how much introspective scanning to add. No flag needed. |

## Called By

- `/start` (first boot or backfill — user's initial aspirations)
- `/aspirations evolve` (replacement aspirations, gap analysis uses `--plan`)
- `/aspirations` Phase 0.5 health (uses `--plan` when below minimum)
- `/aspirations` Phase 2 alignment check (uses `--plan` when alignment data suggests it)
- `/aspirations` Phase 2 no-goals fallback (uses `--plan`)
- `/aspirations` Phase 7 archival (uses `--plan` when aspiration completes)
- `/respond` directive routing (user says "add aspiration about X")

## Step 0: Load Conventions

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

## Step 1: Read Self

```
Read agents/<agent>/self.md → extract Self (body content after front matter)
IF agents/<agent>/self.md is empty or missing:
    ABORT: "Cannot create aspirations — Self is not defined. Run /start to set up."
```

## Step 1.5: Execution Feedback Review

Before creating new goals, review feedback from agents who executed previous goals.
This creates a learning loop on goal quality — if past goals had low clarity or
wrong scope estimates, adjust the new ones accordingly.

```
Bash: feedback-scores.sh
# One read of the feedback channel (last 7 days). Prints each score's mean,
# a "▸ FEEDBACK:" line for any mean under 3.0/5, and every non-empty note.
FOR EACH printed ▸ FEEDBACK line, apply it to the goals this run writes:
    clarity      → more detailed descriptions, explicit prerequisites and context
    scope        → more conservative scope; break large goals into smaller ones
    verification → more specific, testable verification criteria
Log each printed note as a pattern for this goal creation session.
```

## Step 1.7: Team State Alignment

```
Bash: team-state-read.sh --field strategic_focus --json
IF strategic_focus.primary is set:
    Align new aspirations with team strategic focus where applicable
    Output: "▸ Team focus: {strategic_focus.primary}"
```

## Step 2: Read Current State

```
Bash: load-aspirations-compact.sh          → IF path returned: Read it (compact aspirations data — IDs, titles, statuses, priorities, categories, skills, recurring, participants, blocked_by, deferred, args, parent_goal, discovered_by, started — no descriptions/verification)
Bash: aspirations-read.sh --summary       → active aspirations only (one-liner per aspiration)
Bash: tree-read.sh --stats                → knowledge coverage
Bash: competence-assess.sh --read        → stage (maturity level)
Bash: config-get.sh aspirations max_active aspiration_scopes default_scope
```

## Step 3: Determine Aspirations

### Mode: from-user

Parse the user's input. Extract aspiration titles + descriptions.

Align with Self:
- If user says "learn about cooking" but Self is "an AI research assistant",
  create aspiration that connects cooking to the Self's purpose, or
  create it as-is if the user explicitly wants it.
- Trust the user's intent — Self guides but does not override explicit requests.

### Mode: from-self

Five-phase autonomous generation (Phases A-D + A.5 stepping stones), from
`from-self` only. Read `core/config/create-aspiration-from-self-phases.md` and run
its phases word for word, in order: Phase A.0 (consolidation gate, may RETURN
with no aspiration), Phase A.0b (domain-phase and demand gate via
`core/scripts/generation_phase_gate.py`, may RETURN), Phase A.evidence (the
evidence-citation rule over every candidate), then Phases A, A.5, B, C, D, D.5
and E. Combine results from all seven phases, deduplicate and prioritize, then
continue at Step 3.7. `from-user` never reads that file.

### Step 3.7: Scope Classification

For each candidate aspiration from Step 3, classify its scope.
Read `core/config/aspirations.yaml` → `aspiration_scopes` for definitions.

```
Classification criteria (in order):
  1. Does this require learning something new?                  → project+
  2. Does this involve building or changing code/infrastructure? → project+
  3. Will this take more than one session of focused work?       → project+
  4. Does it span multiple knowledge tree categories?            → initiative
  5. Is it a quick tactical response to a known problem?         → sprint

Default: "project" for from-self without explicit context.
Sprint: only for genuinely small tactical work (a single well-understood fix,
  a cleanup, a reactive response to a specific known problem).
Initiative: cross-cutting concerns, strategic directions, or phased multi-project work.

Cognitive primitive goals (Unblock/Investigate/Idea) are scope-exempt —
  they are always lightweight regardless of the parent aspiration's scope.

Set scope on the aspiration JSON: "scope": "sprint" | "project" | "initiative"
Also set: "sessions_active": 0

Log: "Scope: {scope} — because {brief justification}"
```

### Context-Aware Routing (no flag needed)

When a caller passes context, the LLM has specific work that needs an aspiration. It should
use that context directly. The introspective scan (Phases A-D) is typically less
relevant in this case, but the LLM decides — maybe the context sparks a broader idea
worth scanning for. Self is still read in Step 1 (alignment with purpose always matters).
The caller just passes context; the skill exercises judgment on how to use it.

### Step 2.5: Self-Grounded Research (`--plan` only, scope-dependent depth)

When `--plan` is set, research externally before generating aspirations.
Self drives the research — ask Self what it WANTS to know.
**Research depth scales with scope.**

```
IF scope == "sprint":
    SKIP — sprint aspirations don't need external research.

Read agents/<agent>/self.md → what are Self's priorities, curiosities, blind spots?
Bash: tree-read.sh --stats --by-l1   # weak L1s: low confidence, EXPLORE
Bash: tree-find-node.sh --text "<direction>" --top 5

IF scope == "project" or scope == "initiative":
    # DEEP RESEARCH MODE — genuine understanding of the problem space.
    # This is NOT lightweight scanning. Project+ aspirations require
    # the agent to understand what it's getting into before committing goals.
    #
    # 1. Formulate 2-4 research questions grounded in Self + aspiration direction
    # 2. WebSearch each question
    # 3. For top 2-3 results per question: WebFetch and READ full content
    #    (not just snippets — understand approaches, pitfalls, testing strategies)
    # 4. Tree deep-dive for the aspiration's likely category:
    #    Bash: retrieve.sh --category {likely_category} --depth medium
    #    Cross-reference research findings against existing knowledge.
    #    What does the agent already know? What contradicts? What's new?
    #
    # 5. Synthesize into a research_brief:
    #    - What approaches exist for this problem?
    #    - What are the common pitfalls and failure modes?
    #    - What testing strategies are used in this domain?
    #    - What dependencies or prerequisites exist?
    #    - What does the agent's existing knowledge say?

    research_brief = {findings, approaches, pitfalls, testing_strategies, prerequisites}
    # Feed into Step 3.5 alongside introspective phases
```

### Step 3.5: Structured Deliberation (`--plan` only)

Self is the judge — re-read Self and evaluate candidates against it.

```
Read agents/<agent>/self.md (explicit re-read — Self anchors the deliberation)

# The LLM now has: introspective candidates (Phases A-D) + web findings
# Self decides what matters. The LLM should:
#   - Ask "Would Self prioritize this?" for each candidate
#   - Consider alignment_data if passed (uncovered priorities, category gaps)
#   - Use judgment on balance — Self may have shifted emphasis since
#     aspirations were created
#
# No rigid rules about "ensure at least 1 of X" — the LLM reads Self,
# reads the data, and makes the call.

Journal the planning cycle for future reflection:
  echo '{"date":"<today>","event":"planning_cycle","details":"--plan deliberation: {N} candidates evaluated, {M} selected","trigger_reason":"<caller context>"}' | bash core/scripts/evolution-log-append.sh
```

## Step 4: Generate Goals

### Step 4a: Domain Context Scan

Orient before generating goals:

```
Read agents/<agent>/self.md → what domain is this agent for?
Bash: tree-find-node.sh --text "<aspiration title>" --top 5
IF Self references an external codebase:
    Scan that project's CLAUDE.md for test frameworks (pytest, jest, gradle test, etc.)
```

A quick scan, not a formal research step.

### Step 4a.5: Plan the Plan (project+ scope only)

Before writing goals, outline the work. The outline is a plan, not a list of goals.

```
IF scope == "sprint": SKIP — sprint goals don't need lifecycle planning.

For each aspiration, outline what has to be understood, what will be built or changed,
how each change will be proved, whether the pieces work together, and what is worth
keeping in the knowledge tree. These are the steps of the work. Step 4b turns results
into goals; the steps become outcomes of those goals.

For INITIATIVE scope — also plan WORK PHASES (temporal):
  - Phase 1 goals (this session + next 1-2): research + initial build
  - Phase 2 goals (sessions 3-5): deepen, test, iterate
  - Phase 3 goals (sessions 5+): advanced, integration, transfer
  Only generate Phase 1 goals now. Record Phase 2-3 plans in
  the aspiration's description for future goal generation.

6. COORDINATION MODE (multi-agent — Amdahl's Law awareness):
   Classify this aspiration's parallelizability:
   - "parallel": Goals are largely independent — multiple agents can work on
     different goals simultaneously without blocking each other. Example:
     research on 3 unrelated topics, independent bug fixes in different modules.
   - "serial": Goals form a dependency chain — each depends on the previous
     one's output. Example: research → design → implement → test → deploy.
   - "mixed" (default): Some goals are independent, some are chained.
     The blocked_by graph determines which. Example: research is parallel,
     but implementation depends on research completing first.
   Set coordination_mode on the aspiration JSON accordingly.
   (Informed by "LLM Teams as Distributed Systems" Finding 1: speedup is
   bounded by the parallelizable fraction — Amdahl's Law.)
```

### Step 4b: Generate Core Goals

**One goal is one result somebody can use or check.** Everything it takes to get there is a
step of that goal and goes into its `verification.outcomes`: understanding the problem, the
change, its test, the read, the merge, the live check, the lesson. A step is a goal of its own
only when it must wait for a later date, or needs another agent, a machine or a person.

**File the fewest goals that reach the aspiration's purpose, and only the ones needed now.**
There is no minimum, at any scope. Later work stays in the aspiration's description until it
is needed. One fix is one goal, and it belongs in an aspiration that exists.

```
Requirements:
  - Specific and actionable (not "learn about X" but "Connect to the
    data source and catalog the data structure" or "analyze JSONL files
    to understand usage patterns")
  - Each with: skill assignment, verification (outcomes + checks),
    priority, blocked_by chain if sequential
  - Use goal types from core/config/aspirations.yaml → goal_templates as
    patterns, but don't force-fit
  - Primitive (single skill, single session, clear deliverable)

Goal structure (pipe to aspirations-add.sh):
  - id: g-NNN-NN
  - title: descriptive action
  - skill: which skill executes this (/research-topic, /review-hypotheses, etc.)
  - participants: [agent] (default)
  - category: the label in use for this subject, else "uncategorized" (never guessed)
    # Check: Bash: category-resolve.sh --label "<label>" ("no-category": not registered)
  - status: pending
  - priority: HIGH/MEDIUM/LOW
  - origin_signal: "parent_aspiration:<this-asp-id>"
    # REQUIRED. The origin-signal gate (core/scripts/origin-signal-gate.py)
    # rejects goals without this field at aspirations-add.sh time. The
    # parent aspiration's own origin_signal (evidence cited in Phase A.evidence
    # or "user_directive" for from-user) transitively licenses its goals.
  - verification:
      outcomes: ["Human-readable success criteria"]
      checks: [{type, target, condition}]
      preconditions: ["What must be true before execution"]
  - blocked_by: [goal-ids] if sequential dependency
```

### Step 4b.5: Dependency Analysis (multi-agent coordination)

For each generated goal, improve delegation quality for multi-agent execution:

1. **Populate `blocked_by` explicitly**: Review all goals — does goal B require output
   from goal A? Add `A.id` to `B.blocked_by`. Prefer over-specifying dependencies
   (safe ordering) to under-specifying (race conditions).

2. **File path annotations** (code-change goals only): Include a `Touches:` line at the
   start of the description listing files the goal will modify. This enables other agents
   to detect potential conflicts when scanning goals.
   ```
   description: |
     Touches: src/main/java/FooVerticle.java, src/test/java/FooTest.java

     Implement the new endpoint for ...
   ```

3. **Route via `participants`**: If a goal is clearly developer work (code changes,
   deployments), set `participants: ["alpha"]`. If it's PM work (audits, research,
   monitoring), set `participants: ["bravo"]`. Default `["agent"]` for either.

(Informed by CAID finding: delegation quality is the #1 factor in multi-agent success.
Explicit dependency chains prevent agents from executing work out of order.)

### Step 4c: How Will I Know It Worked?

For each goal that builds, changes or creates something, ask what could go wrong and what
would catch it if it came back. Write that test into the goal's own `verification.outcomes`,
never as a second goal: whoever makes the change proves it, while the change is still in hand.

- The test exercises the change. A check that a file exists is not a test.
- If you cannot name the test, the goal is under-specified: rewrite it until you can.
- When several goals must work together, the last of them carries the end-to-end check as one
  of its outcomes.

### Step 4d: Final Shaping

Review the full goal list for:
- Primitiveness (single skill, single session, clear deliverable)
- Results, not steps: a goal that only plans, tests, reads, merges or writes up another goal's
  work goes back into that goal as an outcome
- Correct blocked_by chain
- Priority: HIGH only when it is needed now; the rest waits as parked goals (`goal-schemas.md`)

**Fresh-eyes / cold-reader pass (MANDATORY when >3 goals go to independent
implementers).** The goals will be executed by an agent that was NOT in the
conversation that produced them. Read each goal AS THAT AGENT:

1. **Cold-reader context** — does the description carry everything a stranger
   needs (files/paths, the WHY, prerequisites), or does it silently assume
   context that lived only in the originating chat? If it assumes, inline the
   missing context now — the executor cannot ask.
2. **Sequencing is `blocked_by`, nothing else** — the selector reads ONLY
   `blocked_by` (not `depends_on`, not prose, not priority — guard-4554). Every
   ordering you INTEND must be an explicit `blocked_by` edge, or the executor
   may run steps out of order. (Re-confirms Step 4b.5 at review time.)
3. **Success criteria live in `verification.outcomes`, not description prose** —
   a mandate buried in prose is honored ~24% of the time
   (prose-mandate-reporting-rate node, g-115-5489), and prose criteria under a
   synonym header ("Acceptance:", "Done when:") slip the write-time
   prose-verification gate, whose marker set is narrower than the population it
   must cover (guard-4894). Move every acceptance bullet into
   `verification.outcomes`; machine-checkable ones into `verification.checks`.

Fix in place before Step 5 — the batch analogue of `pre-completion-review.md`:
self-critique before the executor inherits the gap.

### Step 4.5: Examples

Don't copy these. Use them to judge what is a goal and what is a step.

**"Fix the authentication token refresh bug"**: ONE goal, in the aspiration that owns
authentication. No new aspiration.
- Outcomes: the race is named from the failure logs; the fix is merged; a regression test
  refreshes one token from concurrent requests; the deployed logs show no failed refresh for a
  day; the pattern is in the knowledge tree if it was not there.
- *It used to be planned as eight goals: research, audit, analysis, fix, test, live check,
  integration test, write-up. Seven of them were steps of the first.*

**Project: "Every record the pipeline drops is noticed"** (3 goals)
1. The validation runner checks one real pipeline end to end (outcomes: checks chosen from the
   data as it is; runner merged with its tests; a run against the live pipeline finds a planted
   bad record)
2. A failed validation reaches the person who can act on it (blocked_by 1; outcomes include one
   real alert read by that person)
3. The remaining pipelines are covered (blocked_by 1)
- *Three results. Reading what exists, the schema, the tests and the write-up are steps inside them.*

**Initiative: the same, phased.** Goals for this phase only. Later phases are two lines in the
description, and become goals when the phase before them has shown what is needed.

## Step 5: Interestingness Filter + Validate (OMNI-EPIC two-stage)

The original novelty check is replaced by a two-stage Model of Interestingness
inspired by OMNI-EPIC (arXiv 2405.15568). Stage 1 (generation-time) shapes
candidate generation in Phases A-D via interestingness criteria. Stage 2
(post-generation) evaluates candidates against the archive.

```
1. Interestingness filter (Stage 2 — post-generation evaluation):
   # Stage 1 already ran during Phases A-D (interestingness criteria in prompting).
   # Stage 2 compares candidates against the archive for structured evaluation.

   # Use stepping stones already retrieved in Phase A.5 (avoid re-fetching)
   # If Phase A.5 was skipped (empty archive), use aspirations-read.sh --summary instead

   For each candidate aspiration:
     a. Identify the 3 most similar items from stepping stones or active aspirations
        (by category overlap, title similarity, domain affinity)

     b. Evaluate against interestingness criteria:
        NOVEL:       Is this sufficiently different from the 3 most similar?
                     (different angle, different scope, different approach)
        LEARNABLE:   Given developmental stage + tree coverage, can we make progress?
                     (not so easy it's trivial, not so hard it'll fail)
        WORTHWHILE:  Does Self endorse this direction? (re-read Self as "judge")
                     Improvement aspirations that deepen existing work score HIGH here.
                     "Improve X" and "Harden X" are worthwhile — do not penalize for
                     similarity to existing work. Similarity is the point for improvements.
        NON-TRIVIAL: Would completing this teach something non-obvious?

     c. Score: ACCEPT (interesting — proceed to cap check)
              REFINE (good direction but needs sharpening — attempt to sharpen)
              REJECT (redundant, trivial, or unlearnable — drop from candidates)

     d. For REFINE candidates: attempt to sharpen the aspiration
        (more specific scope, different angle, harder variant, adjacent problem)
        Re-evaluate sharpened version. If still REFINE → REJECT.

     e. Log filter decisions to evolution-log for meta-learning:
        echo '{"date":"<today>","event":"interestingness_filter","details":"<title>: <verdict> — <reason>","trigger_reason":"create-aspiration"}' | bash core/scripts/evolution-log-append.sh

   # Reject if DUPLICATING existing work (same scope, same approach, same goals).
   # Do NOT reject aspirations that DEEPEN, IMPROVE, or HARDEN existing work —
   # "Improve X" is intentionally similar to "X" and that is correct.
   Compare accepted candidates against aspirations-read.sh --summary
   IF duplicates existing active aspiration (same scope + approach) → REJECT
   IF deepens/improves existing active aspiration → KEEP (consolidate-before-expand)

1.5. Cross-store contradiction check (G7 / R9):
   Title-matching against active aspirations catches obvious duplicates but
   misses contradictions encoded in reasoning-bank or guardrails — e.g.,
   "we already tried this approach and it failed for reason X" or
   "guardrail Y forbids this class of work right now". Per
   `.claude/rules/retrieve-before-deciding.md` decision point 5 ("adding a
   new aspiration") and `.claude/rules/consolidate-before-expand.md`.

   For each ACCEPTED candidate:
     Bash: retrieve.sh --category "{candidate.category} {candidate.title}" --depth shallow

     From the returned JSON, evaluate:
       - guardrails[] whose rule constrains this category right now
         (e.g., "no new X aspirations while blocker Y exists")
         → If a guardrail blocks: REJECT, log the guard-NNN ID
       - reasoning_bank[] entries describing failed attempts at this aspiration
         shape in the last 30 days (look for failure_lesson + same category)
         → If 2+ recent failures: DOWNGRADE priority by one level
         (HIGH→MEDIUM, MEDIUM→LOW); add a precondition goal that addresses
         the failure pattern before the main work
       - reasoning_bank[] entries that describe a SIMPLER alternative that
         would achieve the same outcome
         → If a simpler alternative is named: REFINE the aspiration to use
         that approach instead of the originally generated one

     Log filter decisions to evolution-log:
       echo '{"date":"<today>","event":"crossstore_contradiction_check","details":"<title>: <verdict> — guards=<count> rb=<count>","trigger_reason":"create-aspiration"}' | bash core/scripts/evolution-log-append.sh

     Fail-open: if retrieve.sh errors, log and proceed with the candidate
     unchanged. A retrieval failure must not block aspiration creation.

2. Cap check:
   max_active = Step 2's config-get.sh value
   current_count = count of active aspirations from Step 2
   new_count = count of ACCEPTED candidate aspirations
   IF current_count + new_count > max_active:
     Bash: aspiration-cap-plan.sh --incoming {new_count} --apply
     # One rule, shared with aspirations-evolve Step 5: lowest priority, then oldest;
     # never an aspiration with a recurring goal, never asp-xw-* (guard-2829); retire
     # when never started (no completed goal, last_selected null), else complete.
     IF still_over: accept only as many candidates as the cap leaves room for.

3. ID assignment (g-328-29 — server-side, in-lock):
   OMIT "id" on the aspiration AND on every embedded goal. The daemon mints
   asp-NNN inside the write lock (max+1 across active ∪ archive) and goal
   ids g-NNN-01.. in array order; read them back from the response
   ("aspiration_id" + "aspiration".goals[].id).
   # Client-side max+1 was the asp-334/asp-335 double-mint race — two
   # agents filing concurrently read the same max. Explicit ids remain
   # supported for transplant/migration callers only.
   IF goals need intra-record blocked_by references (g-NNN-02 waits on
   g-NNN-01): file the aspiration with "goals": [], then add goals one at
   a time via aspirations-add-goal.sh (which also mints in-lock), wiring
   blocked_by to the ids read back from each response.
```

## Step 5.7: Supply-Gate Pre-flight (from-self)

The interestingness filter above is a judgment you grade yourself on; the
aspiration-supply gate is the script that checks it. Run it on every
ACCEPTED candidate BEFORE Step 6 so a refusal arrives as structured
feedback, not a 400 after the record is assembled. Same evaluator the
daemon runs at write time. `user_directive` is for what the user asked: never for an
aspiration that came from your own idle state or from another aspiration's completion,
because that label exempts it from every gate.

```
FOR EACH accepted candidate:
    Bash: echo '<candidate-json incl. supply_evidence>' | py -3 core/scripts/aspiration-supply-gate.py --output human
    # rc 0 = pass (or not gated: user-directed origins are never gated)
    # rc 1 = would block — the output names each failing check and the remedy
    IF rc == 1:
        Log: echo '{"date":"<today>","event":"supply_gate_refused","details":"<title>: <failing checks>","trigger_reason":"create-aspiration"}' | bash core/scripts/evolution-log-append.sh
        # DROP the candidate. Do NOT reword it to slip past the checks and do
        # NOT pass --override-supply from this path (the override exists for
        # user/operator-directed re-filing only). The ONE permitted retry: a
        # referents_unverified refusal where a NAMED referent genuinely exists
        # and was simply omitted from `checked` — add it and re-run once.
        remove candidate from the pool

IF the pool is now empty:
    RETURN {created: 0, reason: "supply-gate: nothing verifiable is missing"}
    # The caller's quiet window (all-blocked B6.5 quiescence / B7 dry-idle
    # backoff) is the correct outcome. Do NOT loop back to Phase A for
    # another batch — the portfolio has not changed since the first pass.
```

## Step 5.8: Plan Check

```
FOR EACH accepted project or initiative, any origin ("plan" block and exit codes: aspirations.md "Project plan"):
    Bash: bash core/scripts/aspiration-plan-check.sh --output human <<'JSON'
    <candidate-json incl. plan and goals>
    JSON
    # rc 3 (would block): repair the plan once, re-run. Still rc 3, or adds_to_line_in_trouble (never repaired,
    # the project waits): remove the candidate and name it, with the line, in the final report.
```

## Step 6: Create

```
For each validated aspiration:
  Build aspiration JSON with all goals (+ supply_evidence on self-generated origins)
  Pipe to: echo '<aspiration-json>' | bash core/scripts/aspirations-add.sh
  IF exit code != 0: report validation error, skip this aspiration
  # `aspiration_supply_blocked` here means Step 5.7 was skipped or the
  # portfolio changed under you — treat it exactly like a 5.7 refusal (drop).
```

**Goal-duplication gate (asp-248 / g-248-01)** fires automatically inside
the daemon's `add` — for each goal in the aspiration, it cross-checks
against (1) partner's team-state `recent_completions`, (2) partner's git
commits in last 48h, (3) active `insight_trigger` findings on the board.
If ANY goal overlaps with partner work, the whole aspiration is blocked.
Pass `--override-duplication "<justification>"` to `aspirations-add.sh`
when the overlap is intentional (e.g. different scope on the same file);
the override is audited (day segments under `world/telemetry/`).

### Step 6.5: Goals that block one another (batch filer)

Goal ids are minted with the aspiration, so inline goals cannot name each other in
`blocked_by`, and the gate above judges the set as one. For such a set, or one the gate
refuses over shared vocabulary, create the aspiration with `"goals": []`, then run
`bash core/scripts/aspirations-file-goalset.sh <plan.json | -> [--dry-run]` with a raised
Bash `timeout`. It files prerequisites-first, never overrides the gate for you (only a
per-goal `override_duplication` naming the matched goal), and resumes: after any
interruption re-run the same command, at a later iteration boundary when an add went
unanswered (it may still land; that goal is held 20 min, guard-7374). Plan format, statuses, exit codes: header of `core/scripts/aspirations-file-goalset.py`.

## Step 7: Log (and Steps 8.5 / 8.6 bookkeeping)

```
One call logs an `aspiration_created` evolution-log event per created aspiration,
builds the Step 8.5 notifications and, from-self only, files the Step 8.6
priority-review question. The `origin_signal` is yours: the Phase A.evidence token
(e.g. "board_post:f-218", "failing_test:widget-task-001", "pending_question:pq-042",
"resolved_hypothesis:h-..."); from-user logs "user_directive". Downstream audits
(`/backlog-report`, `/agent-completion-report`) surface its distribution.

  Bash: aspiration-announce.sh --mode {from-user|from-self} --trigger "<phase>" \
      --asp <asp-id>[=<origin_signal>] [--asp ...] [--source world|agent]
  (from-self refuses an --asp without its evidence: Phase A.evidence drops
  candidates rather than backfill.)
```

## Step 8: Report

Output created aspirations with titles, goals, and rationale:

```
### Aspirations Created

**asp-NNN: [Title]** (priority: HIGH)
Motivation: [Why this serves the Self]
Goals:
  1. g-NNN-01: [Goal title] (skill: /research-topic)
  2. g-NNN-02: [Goal title] (skill: /review-hypotheses)
  ...
```

## Step 8.5: Notify User

For each entry of Step 7's `notifications` (one per new aspiration), notify the user
about it. (Check world/forged-skills.yaml for a skill whose triggers match "notify
the user" and invoke it with the entry's subject and message. If no matching skill is
registered, fall back to a `participants: [agent, user]` goal via
aspirations-add-goal.sh. Never block aspiration creation on notification failure.)

## Step 8.6: Priority Review Request (from-self only)

IF invocation mode is NOT "from-self": SKIP this step (`from-user` aspirations
already reflect the user's intent).

```
Step 7's call already ranked ALL active aspirations (priority, then id), filed
pq-priority-review-{today} with default action "Proceeding with current ranking",
and returned the decision-needed notification as the last `notifications` entry.
Send it as in Step 8.5 and continue immediately — do NOT block.
Bash: echo "create-aspiration phase documented"
```

## Chaining

- **Called by**: `/start`, `/aspirations evolve` (`--plan` for gap analysis), `/aspirations loop` (Phase 0.5/2/7 with `--plan`, no-goals with `--plan`), `/aspirations-spark` (sq-007, sq-c05), `/respond`
- **Calls**: `aspirations-add.sh`, `aspirations-complete.sh`, `aspirations-retire.sh`, `aspiration-announce.sh` (Step 7), user notification (Step 8.5), priority-review pending question (Step 8.6)
- **Reads**: `agents/<agent>/self.md`, `aspirations-read.sh`, `tree-read.sh`, `agents/<agent>/developmental-stage.yaml`, `core/config/aspirations.yaml`
- **Web research** (`--plan` only): WebSearch for Self-grounded queries (Step 2.5)

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
The pending-question write (Step 8.6) and notification call are tool calls and satisfy
this when present. If neither fires, end with `Bash: echo "create-aspiration complete"`.
