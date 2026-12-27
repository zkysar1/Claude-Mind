---
name: aspirations-verify
description: "Phase 5 of the aspirations loop: verifies a just-executed goal using hypothesis outcomes, unified outcome/check evaluation, Q1-Q4 escalation, streak tracking, and dependent-goal unblocking. Use when /aspirations-execute finishes and the loop must confirm the goal met its criteria before state-update fires. Internal sub-skill with two callers: the aspirations loop, and worker-loop Phase 4a at scope=own-unit; assumes the just-executed goal is still in working context."
user-invocable: false
parent-skill: aspirations
conventions: [aspirations, goal-schemas]
minimum_mode: autonomous
execution_history:
  total_invocations: 0
  outcome_tracking:
    successful: 0
    unsuccessful: 0
    success_rate: 0.0
  last_invocation: null
revision_id: "skill-bootstrap-aspirations-verify-c60403"
previous_revision_id: null
---

# /aspirations-verify — Goal Completion Verification

Verifies whether a goal achieved its desired end state after execution.
Handles hypothesis goals, unified verification checks, and the Q1/Q2/Q3
structured escalation protocol for goals with empty checks.

## Abbreviation Policy

Mandatory writes: `core/config/obligation-schema.yaml` → `obligations.verify`.
Before abbreviating, `Bash: obligation-abbreviate.sh --obligation verify --condition <routine|tight> --outcome-class <routine|deep>`.
It checks the claim against what the learning-gate audit (Phase 9.5d) will read and
prints the journal lines to write into this iteration's journal entry, in order
(the claim, then for the tight zone the banner line verbatim), plus `minimum_inline`.
Exit 3 = not allowed: run this Skill in full.
`outcome_class` is this execution's (Phase 4-post, or worker-loop's `--outcome`),
never a goal-record field. Then satisfy `minimum_inline`. A bare status write is NOT a verify.

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter.

## Inputs (from orchestrator)

- `goal`: The executed goal object (with verification field)
- `result`: Execution result (from Phase 4)
- `source`: Queue origin (`"world"` or `"agent"`) — pass `--source {source}` to all `aspirations-*.sh` calls
- `prior_checks`: dict (optional, default `{}`) — map of checks already passed in a prior turn that was interrupted by autocompact or graceful stop. Keys: `q1_passed`, `q1_artifact`, `q1_5_passed`, `q1_5_checklist`, `q2_passed`, `q2_failure_mode_checked`, `q3_scope`, `q4_passed`, `standard_checks_passed`. Threaded in by the Phase -1.4 Graceful Stop Handler from `iteration-checkpoint.json`'s `phase_progress` field. See [core/config/conventions/compact-recovery.md](core/config/conventions/compact-recovery.md) "Iteration Checkpoint `phase_progress` Field".

- `scope`: `"full"` (default) or `"own-unit"` (g-306-417) — a worker Body verifying only the goal it just executed (worker-loop Phase 4a, before the mechanical close). Runs each per-goal section below for that goal alone; skips the cross-Body residue (streaks, sampled review). A pass means the criteria were met on THIS Body, never that its code landed (guard-4638). Why: `core/config/rationale/worker-verify-own-unit.md`.

## Outputs (to orchestrator)

- `goal_completed`: Boolean — did the goal pass verification?
- `aspiration_complete`: Boolean — is the parent aspiration now fully complete? Under `scope == "own-unit"` this is REPORTED only; closing the parent aspiration stays reducer-side.

## Hypothesis Goal Verification

```
if goal.hypothesis_id:
    if result == "CONFIRMED" or result == "CORRECTED":
        if not goal.recurring:
            Bash: aspirations-update-goal.sh --source {source} <goal-id> status completed
            Bash: aspirations-update-goal.sh --source {source} <goal-id> completed_date <today>
            Bash: aspirations-update-goal.sh --source {source} <goal-id> achievedCount <N+1>
        # RECURRING GOALS: do NOT write completed_date, achievedCount, lastAchievedAt,
        # currentStreak or longestStreak by hand — the canonical close path already
        # writes all five, so a hand-write here is a SECOND WRITER. It is not a
        # harmless duplicate: see "Recurring Streak Logic" below (guard-1604).
        Unblock dependent goals
    elif result == "EXPIRED":
        Bash: aspirations-update-goal.sh --source {source} <goal-id> status expired
    else:
        # PENDING — hypothesis hasn't resolved yet
        Bash: aspirations-update-goal.sh --source {source} <goal-id> status pending
```

## Unified Verification Checks

### Mechanical Pre-flight (one call, g-375-48)

Every check below that needs no judgement to RUN is one script and ONE call:
the structured `checks[]`, Q1's closure-evidence table, artifact probe and
positive-state audit, and Q4. It makes those steps' checkpoint, diary and
sensory_buffer writes, and prints one verdict listing every finding
with its remedy:

```
Bash: bash core/scripts/verify-preflight.sh --goal <goal-id> --source <source> \
        [--artifact <Q1 file>]... [--source-file <cited source>] \
        [--claim "<Q1 file-state claim>" --evidence "<in-turn Read/ls output>"] \
        [--summary-file <closure note, when the record has none>] [--status skipped|blocked]
```

rc 0 = nothing failed, 3 = a FAIL, 4 = a check could not run (not a pass).
Never pipe it (guard-1150). Fix EVERY finding, re-run once. SKIPPED
means it did not apply: not evidence. With an `--artifact`, run
`retrieve.sh` first, whatever `checks` holds: Q4 SKIPS on an empty manifest
(g-115-10759). Why: `core/scripts/verify-preflight.py`.

### Scripted Check Evaluation

Structured `verification.checks[]` entries are evaluated by
`verify-check-eval.sh --goal <goal-id> --all` (sister script to `predicate.py`),
which the pre-flight runs; its `checks` line reads the flags. Empty `checks[]`
falls through to the Q1/Q2/Q3 Empty-Checks Escalation Protocol below — the
scripted path handles structured checks only; Q1/Q2/Q3 is the LLM-judgment
path for investigation / novel-research goals that legitimately lack
structured checks.

```
checks line:
  PASS    (flags = []):             all_passed → standard-pass path
  SKIPPED (checks_empty):           fall through to Q1/Q2/Q3 (LLM evidence)
  SKIPPED (checks_unevaluatable):   fall through to Q1/Q2/Q3 — same as checks_empty
  FAIL    (checks_failed):          goal fails verification; mark pending; record blocker if warranted
  "string check(s) are yours":      string checks exist (has_string_checks); run Q1/Q2/Q3 too
```

`checks_unevaluatable` (g-115-4849) means the evaluator COULD NOT RUN a check,
not that the work is undone, and a genuine failure outranks it. Why, and how
wide this fall-through is: `core/config/rationale/verify-check-unevaluatable.md`.

### Sub-Phase Checkpoint Helper (shared by Q1/Q2/Q3 and standard checks)

Each Q-check and the standard-checks block writes its outcome to
`agents/<agent>/session/iteration-checkpoint.json` via the single-writer wrapper
(g-248-36). This makes verify resumable mid-phase: if autocompact or graceful
stop interrupts after Q1 passes but before Q3 runs, the re-invoked verify
sees `prior_checks.q1_passed` and skips Q1. Pattern (reused below, one line
per write — dotted `phase_progress.<key>` paths deep-merge into existing
phase_progress dict):

```bash
bash core/scripts/loop-state-save.sh update --set "phase_progress.<key>=<value>"
```

The wrapper provides typed-key validation, atomic tempfile+rename, and
deep-merge into nested dicts. The checkpoint auto-deletes at `LOOP_CONTINUE`,
so `phase_progress` resets on any successful iteration.

Each check also appends a diary breadcrumb (`execution-diary.sh append`, JSON
on stdin) so `postcompact-restore` surfaces Q-check outcomes in fresh context.

### Pre-Escalation Retrieval (G2 / R6)

Before answering Q1/Q2/Q3, load verification-related guardrails and
reasoning-bank entries so the answers are checked against accumulated
anti-patterns rather than written from memory.

Per `.claude/rules/retrieve-before-deciding.md` decision point 2 ("verifying
a goal's outcome"), this retrieval is mandatory whenever `checks` is empty
AND no prior_checks shortcut applies. Fail-open: if retrieve.sh errors,
log the failure and proceed to Q1/Q2/Q3 anyway — verify must not block.

```
IF len(checks) == 0 AND NOT (prior_checks.q1_passed AND prior_checks.q2_passed AND prior_checks.q3_scope):
    # Token-overlap match against verification anti-patterns
    Bash: retrieve.sh --category "verification escalation Q1 Q2 Q3 evidence anti-pattern" --depth shallow

    From the returned JSON, surface to the Q1/Q2/Q3 answers:
      - guardrails[] whose rule mentions positive-state, negation-claim,
        artifact-evidence, schema-probe, exhaustive-search, or canonical-probe
      - reasoning_bank[] entries flagged with verification or
        verify-before-assuming categories

    Use the loaded entries to:
      1. Sharpen Q1: does the claimed artifact match an entry's "what counts
         as evidence" pattern? If a guardrail (e.g., guard-346 output-completeness,
         positive-state-gate companion) flags the claim shape, Q1 must run
         the explicit probe before passing.
      2. Sharpen Q2: do any retrieved entries describe failure modes for this
         goal's category that the agent should explicitly check?
      3. Sharpen Q3: do any entries warn about unit-only verification for this
         class of work?

    Diary breadcrumb:
      echo '{"entry_type":"finding","goal_id":"<goal.id>","content":"Verification retrieval: rb=<N> guard=<M> loaded"}' | bash core/scripts/execution-diary.sh append

ELSE:
    Skip   # checks[] non-empty, or prior_checks already loaded what it needed
```

### Collaborative Goal Agent-Leg Terminal State (g-305-04)

Fires BEFORE Q1/Q2/Q3, ONLY for a collaborative goal that declares an agent leg.

```
IF "user" in (goal.participants or []) AND goal.verification.outcomes_agent_leg is a non-empty list:
    Read core/config/verify-agent-leg-digest.md and run its branch (word for word there):
    agent leg met -> close "agent-leg-complete" and SKIP Q1/Q2/Q3; else continue below.
ELSE: skip this branch entirely and verify exactly as before.
```

### Empty-Checks Escalation Protocol (Q1/Q2/Q3/Q4)

When `len(checks) == 0`, the agent MUST answer three structured questions.
Each Q respects `prior_checks` — a Q already passed in a prior turn is skipped.

**Assertion format requirement**: every Q-answer obeys `communication-clarity.md`
Rule 6 — "X is Y because Z", citing the evidence source. A hedge on an outcome the
execution actually produced ("possibly", "appears to") forces re-verification,
because a reader cannot tell ambiguous evidence from a shallow look.

**Q1 EVIDENCE**: "What concrete artifact (file, output, state change, commit) proves
this goal succeeded?" Must reference a checkable artifact.
- `IF prior_checks.q1_passed`: log `"Q1 skipped (prior checkpoint: artifact={prior_checks.q1_artifact})"`; skip to Q2.
- Else: if references concrete artifact → attempt to verify (Read file, check existence).
  - If artifact verification fails: `all_passed = false`, status → pending.
  - If no concrete reference: `all_passed = false`.
- **Closure-evidence table** (g-375-05, every scope): the closure note carries one
  `OUTCOME <n>: MET — <measured value>. Source: <...>` row per verification outcome
  (spec: goal-schemas.md § Closure Evidence Table). The pre-flight's
  `closure-evidence` line is `closure-evidence-gate.py`, the gate do_verify runs
  before the status write. FAIL = Q1 FAIL (`all_passed = false`); fix the rows it names.
- **On Q1 PASS**: the pre-flight's `q1` line reads PASS when the table passed and
  no artifact or claim failed, and it writes `phase_progress.q1_passed` and
  `q1_artifact` with their diary line. OPEN (the table check did not apply):
  judge Q1 yourself and write that pair per the Checkpoint Helper above.
- **Positive-state audit on Q1 claim** (verify-before-assuming.md Positive
  File-State Claims): if the Q1 artifact claim references a specific file
  (e.g., "handoff.yaml reflects session N", "config.yaml contains Y"), the
  claim must be backed by an in-turn Read/ls/stat of that file — not narrated
  from prior-session memory. Pass it to the pre-flight as `--claim`, with the
  in-turn Read/ls outputs as `--evidence`; its `positive-state` line is
  `positive-state-gate.py`'s verdict. FAIL = claim unverified → `all_passed = false`,
  status → pending; the pre-flight appends the `verification_gap` to sensory_buffer.
  Re-read the file before re-verifying. Known false positive → re-run with
  `--override-positive-state "<justification>"`.

**Q1.5 GENERATED CHECKLIST** (TICKing All the Boxes, 2410.03608 — BRD Gap 15;
runs only when Q1 passed): decompose "did this goal succeed?" into a concrete,
artifact-checkable checklist, then surface verification dimensions the goal's
OWN criteria never declared. Primarily DETECTIVE — its escalation gate is
conservative (covered-criterion failures only); its main product is the
goal-template-improvement signal in `meta/missing-verification-criteria.jsonl`.
- `IF prior_checks.q1_5_passed`: log `"Q1.5 skipped (prior checkpoint)"`; skip to Q2.
- `IF outcome_class == "routine" OR context_budget.zone == "tight"`: abbreviate —
  run a 3-item mental checklist, skip logging, log `"Q1.5 abbreviated ({condition})"`;
  skip to Q2. (The gaps it would surface on routine / at-budget work are low-value.)
- Else:
  1. GENERATE 5–10 yes/no checklist items from `goal.title` + `goal.description`
     + the goal's primary action/skill. Each item is one concrete property a
     correct artifact MUST have — phrased as a checkable yes/no question, NOT a
     restatement of the goal. Span four dimensions: deliverable PRESENCE, content
     CORRECTNESS, INTEGRATION/wiring, and absence of obvious BREAKAGE.
  2. EVALUATE each item against the produced artifact(s) → pass / fail / NA.
     Reuse the evidence already in hand from Q1 plus targeted Read/Grep. Do NOT
     re-execute the goal.
  3. CLASSIFY each item's coverage: is this property already represented in
     `goal.verification.outcomes` or `goal.verification.checks` (semantic match,
     LLM judgment)? COVERED = an existing verification entry would catch its
     failure; UNCOVERED otherwise.
  4. RECORD with one call (items as a JSON list of
     `{"item","result":"pass|fail|na","coverage":"covered|uncovered|carried"}`;
     `carried` = a covered failure whose covering outcome is already a `NOT MET`
     Closure-Evidence-Table row deferred to a live carrier, g-375-05,
     `fresh-eyes-close` check 1, which alone does NOT force status → pending):
     ```bash
     bash core/scripts/q15-record.sh --goal <goal.id> --source <source> \
       --category <goal.category> --artifact "<Q1 artifact>" --items-file <items.json>
     ```
     It splits the failures. A COVERED failure is a real miss Q1's single-artifact
     check was too shallow to see: rc 3 → `all_passed = false`, status → pending
     (the script appends each as a `verification_gap` to sensory_buffer).
     UNCOVERED failures NEVER gate — they are gaps in how the goal DECLARED its
     criteria, logged by `missing-criteria-log.sh` for goal-template
     improvement, so an over-strict item can only log, never block.
     It also sets the `q1_5_passed` / `q1_5_checklist` checkpoint keys and writes
     the diary line; a failed write is reported, never a verdict.

**Q2 NEGATIVE CHECK** (only when Q1 passes): "What would it look like if this
APPEARED to succeed but actually failed? Did I check for that?"
- `IF prior_checks.q2_passed`: log `"Q2 skipped (prior checkpoint: failure-mode={prior_checks.q2_failure_mode_checked})"`; skip to Q3.
- Else: HARD GATE — if you CAN name a failure mode but DIDN'T check → check NOW.
  - If check reveals problem: `all_passed = false`, status → pending.
  - If vague/empty: soft signal → append `verification_gap` to sensory_buffer.
- **Automated negation check (rb-229 capability-gate extensions, g-115-44/g-115-45 wire-up, rb-245 zero-count extension):**
  Extract any negation claim from the result text or your Q2 failure-mode answer
  ("isn't built", "is down", "0 records have Y", "missing field") and run ONE command.
  It runs the knowledge gate (exhaustive-search-gate), the infrastructure gate
  (verify-before-assuming-gate, only when the gate's own classifier calls the claim
  infrastructure) and the statistical gate (zero-count-gate, after jsonl-field-probe
  when you name the file and field). Each gate is a no-op on text it does not match.
  ```bash
  bash core/scripts/negation-gates.sh --claim-text "<negation>" \
    [--tiers-used "<csv>" --queries-count <N>] [--signals-count <N_nonsilent> --infra-check-run] \
    [--probe-file <jsonl-path> --probe-field <dot.path>]
  ```
  Exit `0` = PASS (no counted gate blocks, or no trigger): pass. `1` = FAIL: treat as
  Q2 FAIL → `all_passed = false`, status → pending, and append `verification_gap` to
  sensory_buffer citing the blocking gate's reason. For a known false positive,
  re-run with `--override <knowledge|infra|zero-count>=<justification>` (the gate
  logs it). `3` = a gate printed nothing readable: run that gate by hand.
  No negation claim in the result → skip.
- **On Q2 PASS** (failure mode named and checked, no problem revealed):
  `bash core/scripts/verify-preflight.sh --goal <goal.id> --source <source> --record-q2 '<one-liner, no apostrophe>'`
  makes the two writes and runs no check. rc 4 = a write failed (`WRITE FAILED:` line);
  `not written:` = the checkpoint is missing or another goal's, only the diary row stands.

**Q3 INTEGRATION SCOPE**: "Did I verify at the integration level
(caller → target → side effect), or only the unit level?"
- `IF prior_checks.q3_scope is set`: log `"Q3 skipped (prior: {prior_checks.q3_scope})"`; proceed.
- Else: assess scope → `"unit"` or `"integration"`.
- **On Q3 assessed**: `bash core/scripts/verify-preflight.sh --goal <goal.id> --source <source> --record-q3 <unit|integration>`
  makes its two writes the same way.

**Q4 ENTITY-FACT PROVENANCE** (g-357-44): "Do the artifact's factual claims rest
on sources this session actually fetched?" Runs only when Q1 named a concrete
file artifact; skip otherwise.
- `IF prior_checks.q4_passed`: log `"Q4 reused (prior checkpoint)"`; proceed.
- Else the pre-flight runs the sampler, `q4-provenance-sample.sh`, over each
  `--artifact`; it picks the claims, not you. Add `--source-file` when the goal
  cites a source the artifact must be faithful to.
  A code artifact (`.py .sh .java .js .ts .lua .luau`) is sampled on its comments
  and docstrings only, so its FAIL is fixed in a comment (g-115-11480).
- `q4` FAIL (a sampled claim is uncited, decoratively cited, or reversed against
  its source) → `all_passed = false`, status → pending. SKIPPED is **not a
  pass**; never count it as evidence. No override flag and no adjudicated close.
- A compaction empties the manifest, so a file read before it FAILs as decorative:
  Read each cited file whole again, then re-run (g-115-10759, Trap 6).
- **On Q4 assessed**, the pre-flight records BOTH keys, `phase_progress.q4_passed`
  and `q4_verdict` (pass | fail | skipped), and the diary line. Why and traps:
  `core/config/rationale/verify-check-unevaluatable.md` § Q4.

### Standard Checks

```
IF len(checks) > 0:
    IF prior_checks.standard_checks_passed matches "<N>/<N>" where N == len(checks):
        log "Standard checks skipped (prior checkpoint: <N>/<N>)"
        all_passed = true
    ELSE:
        all_passed = (the pre-flight's checks line reads PASS)
        # It records phase_progress.standard_checks_passed=<passed>/<total>
        # and the diary line itself.
```

### On Pass

```
if all_passed:
    if not goal.recurring:
        Bash: aspirations-update-goal.sh --source {source} <goal-id> status completed
        Bash: aspirations-update-goal.sh --source {source} <goal-id> completed_date <today>
        Bash: aspirations-update-goal.sh --source {source} <goal-id> achievedCount <N+1>
    # RECURRING GOALS: do NOT write completed_date, achievedCount, lastAchievedAt,
    # currentStreak or longestStreak by hand — the canonical close path already
    # writes all five, so a hand-write here is a SECOND WRITER. It is not a
    # harmless duplicate: see "Recurring Streak Logic" below (guard-1604).

    # OUTPUT-CENTRIC HANDOFF (arXiv 2603.28990: factual outputs > status)
    # Generate output_summary BEFORE unblocking — dependent goals need it.
    IF source == "world":
        output_summary = one-line factual summary of WHAT was produced/found/changed
        echo "${output_summary}" | Bash: board-post.sh --channel coordination --type handoff --tags ${goal.id},${goal.category}

    Unblock dependent goals (with output passing — see below)
```

### Unblock Dependent Goals (with Output Passing)

When unblocking goals that depend on this completed goal, inject the output
into dependent goals that declared `depends_on` (see goal-schemas.md). This
is bash-enforced via `dependent-unblock.sh` (rb-428 lineage). The wrapper
walks both world and agent aspirations.jsonl, removes `<completed-goal-id>`
from any goal's `blocked_by`, and prepends `## Predecessor Output (<id>)\n
<summary>\n\n` to the description of any goal whose `depends_on` lists this
id. `--source` is this goal's queue: if the other queue holds a goal of the
same id, its goals mean that one and stay as they are. Idempotent via the
marker check; per-goal failures are reported in the returned `skipped[]`
array without aborting the loop.

```
Bash: bash core/scripts/dependent-unblock.sh --source {source} --goal <completed-goal-id> --summary "${output_summary}"
```

The wrapper stamps `unblocked_by = <completed-goal-id>` and
`unblocked_summary = ${output_summary}` on each dependent goal so consumers
(downstream agents, audit tooling, postcompact-restore) can see which
predecessor produced the injected text. Replaces the prior LLM-orchestrated
loop that was silently drifting (early sessions skipped the description
prepend; the rb-428 family hoists each such loop into a single bash unit).

### On Fail

```
Bash: aspirations-update-goal.sh --source {source} <goal-id> status pending  # retry next cycle
log "Goal executed but verification check failed"

# Breadcrumb: postcompact-restore surfaces the last 10 diary entries to the next turn
echo '{"entry_type":"failure","goal_id":"<goal.id>","content":"Verify failed: <reason>"}' | bash core/scripts/execution-diary.sh append

# Post what was learned from the failure (not just "failed")
IF source == "world":
    failure_summary = one-line summary of what was attempted and why it failed
    echo "${failure_summary}" | Bash: board-post.sh --channel coordination --type release --tags ${goal.id},${goal.category}
```

## Recurring Streak Logic

Recurring goals NEVER set status to "completed" — they stay "pending".
Goal-selector time gate prevents re-selection until `interval_hours` elapses.

**DO NOT WRITE ANY OF THESE FIELDS BY HAND (guard-1604).** `lastAchievedAt`,
`currentStreak`, `longestStreak`, `completed_date` and `achievedCount` are all
written by the canonical close path on a recurring goal. The block below
DESCRIBES what that path computes so a reader can interpret the values — it is
NOT a set of commands to run.

It is worse than a harmless duplicate: `lastAchievedAt` is an INPUT read
immediately before it is overwritten, so a hand-write collapses `elapsed` to ~0
and the close derives a flattering UNBROKEN streak from it (measured: true 19.1h
gap recorded as streak 4, not 1).

**Re-running the close does NOT repair it.** The original timestamp is gone, so
each re-run reproduces the same wrong streak. The suppressed streak-break signal,
not the wrong number, is the real cost. Why:
`core/config/rationale/recurring-streak-hand-write.md`.

```
# DESCRIPTIVE — what the canonical close path computes. Do not execute.
interval = goal.interval_hours (fallback: remind_days * 24, default: 24)
elapsed  = hours_since(goal.lastAchievedAt)   # read BEFORE the overwrite
                                              # (this is why a hand-write corrupts it)
if elapsed is not None and elapsed > streak_mult * interval:  # streak_mult: SSOT core/config/aspirations.yaml recurring.streak_mult
    new_streak = 1                 # Missed interval — reset
else:
    new_streak = currentStreak + 1
# the close path then writes lastAchievedAt, currentStreak and longestStreak
```

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.

## Chaining

- **Called by**: `/aspirations` orchestrator (Phase 5)
- **Calls**: `aspirations-update-goal.sh --source {source}`
- **Reads**: Goal verification field, hypothesis result
