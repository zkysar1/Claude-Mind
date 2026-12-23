---
name: aspirations-execute
description: "Phase 4 of the aspirations loop: executes a selected goal end-to-end with precondition checks, LLM-driven intelligent retrieval, memory deliberation, subagent delegation, primary execution, fail-fast cascade, experience archival, context-utilization feedback, domain post-execution steps (commit/push per world/conventions), knowledge reconciliation, and batch execution. Fires only when called from inside the /aspirations orchestrator — after /aspirations-select has chosen a goal and /decompose has broken it into primitives. Never invoke directly from reader or assistant mode."
user-invocable: false
parent-skill: aspirations
triggers:
  - "Phase 4"
conventions: [aspirations, pipeline, experience, tree-retrieval, retrieval-escalation, goal-schemas, infrastructure, reasoning-guardrails, agent-spawning]
minimum_mode: autonomous
revision_id: "skill-bootstrap-aspirations-execute-0cf4df"
previous_revision_id: null
---

# Phase 4: Goal Execution

Invoked as Phase 4 of the aspirations loop after goal selection (Phase 2) and decomposition (Phase 3). Covers the full execution pipeline: precondition checking, intelligent LLM-driven retrieval, memory deliberation, agent delegation, primary execution, fail-fast cascade, experience archival, context utilization feedback, domain post-execution steps, knowledge reconciliation, and batch execution.

## Inputs (from orchestrator)

- `goal`: Selected goal object from Phase 2
- `aspiration_id`: Parent aspiration ID
- `source`: Queue origin (`"world"` or `"agent"`) — pass `--source {source}` to all `aspirations-*.sh` calls
- `batch_mode`: Boolean (from Phase 2)
- `outcome_class`: Set by Phase 4-post after execution

---

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

## Execution Autonomy Rule

The agent makes ALL decisions autonomously during goal execution — never
stops to ask "should I push?" or "what next?". Phase 4.2 domain steps handle
push/deploy; the loop handles selection.

For significant judgment calls (architecture choices, deploy strategy,
trade-offs), pick the safer/simpler option when unsure, then log it on the
decisions board, never as a goal naming the user (`.claude/rules/self.md`):
`echo "I decided {X} because {Y} — override if you disagree" | bash
core/scripts/board-post.sh --channel decisions --type decision --tags {goal}`.
Continue immediately.

---

## Cognitive Primitives (Always Available)

During ANY phase — goal execution, error handling, reflection, spark checks —
the agent can create goals from things it notices. Five types: **Unblock**
(CREATE_BLOCKER only — see its digest), **Investigate**, **Idea**,
**Maintain** (inline framework fix, `status: completed` on creation),
**Cross-Agent Insight** (posted to findings board).

Full schemas, the Maintain inline-fix rationale, and the Cross-Agent Insight
tag spec live in `core/config/cognitive-primitives-digest.md`. Load on-demand:

```
Bash: load-cognitive-primitives.sh → IF path returned: Read it
# Then file the primitive per the digest schema.
# See guard-148 (Maintain) and core/config/conventions/board.md (Cross-Agent Insight).
```

A single event can spawn all five primitives simultaneously — they are NOT
mutually exclusive. Dedup before filing: check pending/in-progress goals for
similar titles first.

---

## Phase 4 Setup: Cross-Agent Env Routing (g-115-978 Option 3)

When the selector pulled this goal from a sibling agent's queue,
`aspirations-select` Phase 2.95 split `source='cross-agent:<sib>'` into
`effective_source='agent'` + `cross_agent_owner='<sib>'` and wrote the latter
into `iteration-checkpoint.json` (validated by `loop-state-save.py` SCHEMA).
This setup fires BEFORE the precondition re-check so every subprocess call
in Phase 4 — including pre-claim update-goal and depth-estimate — routes
through the owner's identity. Without it, calls write to THIS agent's queue
and the cross-pulled goal never lands back in the sibling's `aspirations.jsonl`.

```
# Through the wrapper, never a hardcoded session path (g-306-136). rc 1: no
# checkpoint, owner empty. rc 3: the checkpoint could not be read; ENV_PREFIX
# stays empty as before, and say so in the Phase 4 output.
Bash: bash core/scripts/loop-state-save.sh read --field cross_agent_owner

IF cross_agent_owner is non-empty:
    # Cross-agent goal. Read core/config/execute-branches/cross-agent.md before any write:
    # which calls take ENV_PREFIX, which never do, the claim's two identities
    # (guard-3584) and the enforced helper cross-agent-write.sh.
    ENV_PREFIX="MIND_AGENT=${cross_agent_owner}"
ELSE:
    ENV_PREFIX=""   # normal execution; no swap
```

`ENV_PREFIX` is the variable name every downstream Bash invocation in this
SKILL.md references when calling an affected script. A non-cross-agent
iteration sets it to empty string and the calls behave exactly as before.

## Phase 4 Preamble: Cost-Ordered Precondition Checking

Before expensive data retrieval (SSH, large files, APIs), check local/cheap
preconditions first: timestamps, git log, file existence, metadata.
See: guard-009

### Pre-Claim Structured Precondition Re-Check

Catches the selector→claim race. The selector already filtered goals with
failing structured preconditions at COLLECT time, but state may have flipped
between selection and now (another agent completed a dependency, a pipeline
produced new output, an upstream process restarted, etc.). Re-evaluate the
goal's structured preconditions cheaply here — before any SSH / API / large
retrieval costs are incurred.

```
Bash: ${ENV_PREFIX} pre-claim-precondition-check.sh --goal {goal.id} --source {source}
# Runs predicate-eval.sh --goal {goal.id} --types structured. On a failure it
# writes defer_reason "precondition_unmet:<failed ids>" + defer_reason_set_at,
# then ALWAYS runs aspirations-release.sh {goal.id} --source {source}: a
# sourceless release defaults to the world queue and leaves an agent-queue
# claim held (MAC14).
IF verdict in ("deferred", "error"):
    Journal: "pre-claim precondition unmet for {goal.id}: {failed_ids} {errors}"
    GOTO Phase 7 (select next goal)
# "pass" = all passed (vacuous empty-list included). "not_found" = warn and proceed.
```

**Distinct from CREATE_BLOCKER**: preconditions are *declared expected
dependencies*, blockers are *unexpected infrastructure failures*. A failed
precondition re-check defers the goal via `defer_reason` (auto-clears when
the predicate flips). It does NOT create a blocker, does NOT cascade-block
same-skill goals, does NOT notify the user.

### Phase 4-pre: Open the Goal (advisory, fail-open)

One call runs the steps that open every goal, in order: `target-state-probe.sh` (are
the identifiers to implement already in the named files? rb-382), the pre-execution
convention, `iteration-push.sh --no-push` (integrate origin before reading code,
g-115-3262; usually silent), `unblock-intake-probe.sh` (an aged Unblock's cited bug
already fixed? g-115-1017) and `forged-skill-surface.py` (the WHOLE forged registry,
no goal argument, unconditional: sig-48). The script's docstring carries the reasons.

```
Bash: ${ENV_PREFIX} bash core/scripts/execute-open.sh --goal {goal.id} --source {source}
# Then act on what it printed (its last line is a JSON summary):
#   TARGET-STATE already_present → Journal: "target-state-probe: " + summary. May go
#     verify-only; never auto-skip: Phase 5 verification still decides.
#   UNBLOCK INTAKE probable-fix-landed → verify-and-close is the expected path, NOT a
#     redundant fix; on confirmation outcome_note "verified-and-closed (intake-probe:
#     probable-fix-landed)". bug-still-present / inconclusive → proceed normally.
#   FORGED SKILLS menu → if a listed skill already does this goal's procedure, invoke
#     it instead of hand-rolling (forged-skill-resolution.md rule 1); Output:
#     "▸ FORGED-SKILL SURFACE: /<skill> already does this - invoking instead". Most
#     goals match none, and passing over the list needs no justification.
```

## Phase 3.9: Pre-Execution Domain Steps

```
IF Phase 4-pre printed PRE-EXECUTION (the world's pre-execution.md exists):
    follow each step; any step returning SKIP → mark goal skipped, GOTO Phase 7.
```

## Phase 3.95: Depth Estimate

Pre-commit a depth tier so the close can't rationalize it; `reflect-on-outcome` logs mismatches
to `meta/depth-calibration.jsonl`.

```
Bash: ${ENV_PREFIX} bash core/scripts/depth-estimate.sh --goal {goal.id} --source {source} --apply
# Writes estimated_depth + estimated_seconds; prints "depth: <tier> <sec>s (<rule>) written". Exit 4 = NOT WRITTEN (tier printed), 3 = unreadable (no tier).
```

## Phase 3.96: Anticipatory Reflection (Devil's Advocate)

Before executing a DEEP goal, predict the 1–4 most likely ways it will fail and record
them. Design + schema: `world/conventions/anticipated-failures.md` (g-306-22 / g-306-07).
DORMANT by default — Gate 2 flag off = zero behavior change (bravo g-306-30 ship condition).

```
# Gate 1: deep goals only, by the tier Phase 3.95 printed (exit 3: none).
IF tier != "deep": SKIP   # no anticipation for routine/standard

# Gate 2: Phase 3.95's deep-tier "Gate 2: on|off|unknown (<why>)" line.
IF off: SKIP   # dormant — the default on ship
IF unknown or no line: SKIP unless core/config/aspirations.yaml → anticipatory_reflection.enabled
#   is true (MISSING or unreadable = false; env GATE_3_96_ENABLED wins when truthy)

Read core/config/execute-branches/anticipatory-reflection.md § "Phase 3.96" and follow it.
```

## Phase 3.97: Inbound Signal Sweep (G6 / R10)

Between goal selection and execution, inbound signals may have arrived —
board posts from partner agents or partner team-state shifts. Without an
explicit sweep, execution proceeds on stale assumptions.

Per `.claude/rules/retrieve-before-deciding.md` decision point 6 ("acting on
an inbound signal"). Note: the access-email skill handles email-class inbound
signals via its own G6/R10 retrieval (Inbound Signal Retrieval section); this
sweep covers the board + team-state surface that the executor sees.

```
# One fail-open command (never blocks execution; a probe that errors is noted
# under `errors`). It reads coordination posts from the last 30m and keeps those
# another agent wrote (author != MIND_AGENT), and finds partner claims on this
# goal, its blocked_by goals or its aspiration, from BOTH in_flight and
# in_flight_bodies (coordination.md: in_flight alone misses worker claims).
# When any signal fired it runs the retrieval for them (goal.category + the
# first 200 chars of the signals, --depth shallow --read-only) and writes the
# diary line.
Bash: bash core/scripts/inbound-signal-sweep.sh --goal {goal.id} --category "{goal.category}" --blocked-by "{goal.blocked_by joined by ,}"
IF count > 0: use `signals` and `retrieved` to decide:
    - a partner claimed a prerequisite or this goal: defer with reason, exit to Phase 7
    - a board post warns of an in-flight conflict: re-check the claim and
      consider release-and-reclaim
```

## Phase 4: Execute (with intelligent retrieval)

```
# status in-progress and `started` ride the claim's --start (g-374-495, g-115-10090); a cross-agent claim stays pending (rb-3673). Write neither.

# Origin integrate, the unblock-intake probe and the forged-skill menu ran in Phase 4-pre.

# ── Encode-Stable-Facts Gate (G17) ─────────────────────────────────
# Before resource-access steps (SSH, AWS CLI, describe-*, list-*, find),
# enforce the three-probe threshold from .claude/rules/encode-stable-facts.md.
# When the goal's primary_action or description references a discoverable
# external resource (shared filesystem path, service endpoint, account
# ID, remote storage location), check whether a locator already exists BEFORE
# issuing discovery probes. The gate is called inline each time the
# agent is about to issue the Nth discovery command for a single resource.
#
# Contract: --resource-id <canonical id> --probe-count <int> [--override "<text>"]
# Exit 0 = pass (below threshold, locator found, or override). Exit 1 = block.
# When blocked: STOP probing, encode the discovered value as a locator in
# world/conventions/ before continuing. See core/config/conventions/resource-locators.md.
#
# Invocation (before each discovery probe for a given resource):
#   Bash: bash core/scripts/encode-stable-facts-gate.sh \
#            --resource-id "<resource identifier>" \
#            --probe-count <N>
#   IF exit 1: encode the value discovered so far as a locator, then
#              read the locator instead of probing further.
#
# Fail-open: gate errors (missing world dir, script crash) exit 0 —
# never blocks execution. The gate is advisory-loud, not hard-block.
# ── End Encode-Stable-Facts Gate ───────────────────────────────────

# ── Intelligent Retrieval Protocol ──────────────────────────────────
# Full pseudocode lives in the execute-protocol digest. Load on-demand:
Bash: load-execute-protocol.sh → IF path returned: Read it
# The digest covers Steps 1-5c (tree summary → primary nodes → supplementary
# → memory deliberation → codebase/web escalation → deliberation-on-hypothesis
# → retrieval influence articulation). Follow the digest's Retrieval Protocol
# section inline; the SKILL.md no longer duplicates it.
# Key side effects to remember:
#   - retrieve.sh --goal auto-writes retrieval-session.json (utilization tracking)
#   - iteration-close.sh do_state_update runs the utilization repair before the
#     Phase 4.26 gate, so feedback lands even if Phase 4.26 skips (g-115-3123)
#   - Step 4b (strategy-apply.sh) closes the meta-strategy → execution loop
#   - Step 5b.1 persists deliberation onto the linked hypothesis record when present
# ── End Intelligent Retrieval ───────────────────────────────────────

# ── Step 5e: Gate D commons-pattern injection (DORMANT — DEFAULT OFF) ──────
# Gate D experiment seam (methodology §4.2, RATIFIED 2026-06-10; R1-R9 binding).
# A/B test: do agents complete goals better when cross-world commons patterns
# are injected at execution time? Arm A = control (no-op); arm B = top-K=5
# commons-pattern injection. SINGLE-BLIND: the executing context reads the
# patterns under a NEUTRAL heading with NO arm/experiment/commons labels (label
# leakage would bias effort). DEFAULT OFF — gate-d-check.sh returns "off" until
# omni flips GATE_D_ENABLED (omni-only; GATE-INTEGRITY 9.5 — agents MUST NOT set
# it, and MUST NOT modify the assignment/flag logic after omni blesses the diff).
# SEAM-1: arm A is a COMPLETE no-op — no injection, no context-budget reservation.
Bash: gate_d_status = bash core/scripts/gate-d-check.sh
IF gate_d_status == "on":
    # Assign + retrieve in one call. goal-text caps description at 500 chars.
    # _gate_d.py reads GATE_D_CORPUS_PATH from env; empty/missing corpus → no_patterns.
    Bash: gate_d_json = bash core/scripts/gate-d-inject.sh \
            --goal-id "{goal.id}" \
            --goal-text "{goal.title}. {goal.description[:500]}" \
            --category "{goal.category}"
    Parse gate_d_json → arm, status, assignment_hash, patterns, patterns_injected,
          pattern_signatures, injection_tokens, retrieval_precision, corpus_size, corpus_source

    # SINGLE-BLIND INJECTION — arm B + status "injected" ONLY. Emit each pattern
    # under a NEUTRAL heading. NO "arm", "Gate D", "experiment", "commons", or
    # "B-arm" token may appear in what the executing context reads — the patterns
    # must be indistinguishable from ordinary supplementary retrieval.
    IF arm == "B" AND status == "injected":
        FOR index, p IN enumerate(patterns, start=1):
            Output (into execution context, before goal.skill runs):
              "-- SUPPLEMENTARY REFERENCE PATTERN ({index}/{patterns_injected}) --"
              "Context:  {p.context}"
              "Approach: {p.approach}"
              "Lesson:   {p.lesson}"
    # arm == "A" (control) OR status in (no_patterns | error): COMPLETE no-op —
    # nothing injected; execution proceeds identically to a Gate-D-off run.

    # ASSIGNMENT telemetry (methodology §4.6) — written BEFORE execution, ONE line,
    # strictly append-only, per-agent. R1: the ayoai-side agent env var is
    # MIND_AGENT (the methodology's $MIND_AGENT is the zds-side name); resolve via
    # $MIND_AGENT. world resolves from $GATE_D_WORLD (settings.json). excluded=true
    # (E7) when status==error. R5: the OUTCOME record (iteration-close do_verify)
    # joins on (agent, goal_id), so goal_id MUST match exactly.
    estimated_depth = "deep" if goal is substantive else "routine"   # advisory heuristic
    assignment_record = {
        "record_type": "assignment", "goal_id": goal.id,
        "aspiration_id": goal.aspiration_id, "agent": "$MIND_AGENT",
        "world": "$GATE_D_WORLD", "arm": arm, "assignment_hash": assignment_hash,
        "injection_status": status, "patterns_injected": patterns_injected,
        "pattern_signatures": pattern_signatures, "injection_tokens": injection_tokens,
        "retrieval_precision": retrieval_precision, "goal_category": goal.category,
        "estimated_depth": estimated_depth, "excluded": (status == "error"),
        "corpus_source": corpus_source, "corpus_size": corpus_size,
        "experiment_version": "gate-d-v1", "timestamp": "$(date +%Y-%m-%dT%H:%M:%S)"
    }
    Bash: append the one-line assignment_record JSON to
          agents/$MIND_AGENT/session/gate-d-telemetry.jsonl (append-only; the
          session/ dir already exists, so no L1 new-top-level-entry concern).
    # Diary breadcrumb (single-blind: NO status/arm — "status=injected" would
    # unblind arm B to a post-compaction reader of this diary [omni bless
    # amendment 2026-06-11]; the marker exists only so a recovered session knows
    # Step 5e already ran for this goal and MUST NOT re-run it — a re-run would
    # append a duplicate ASSIGNMENT record):
    Bash: echo '{"entry_type":"observation","goal_id":"{goal.id}","content":"step-5e context preparation complete"}' | bash core/scripts/execution-diary.sh append
# IF gate_d_status == "off" (the DEFAULT): skip Step 5e entirely — zero overhead,
# no telemetry, execution identical to pre-Gate-D behavior.
# ── End Step 5e ───────────────────────────────────────────────────────────

# Team-Based Research Delegation (optional — tool, not rule)
#
# The host MAY dispatch read-only team agents via TeamCreate + Agent
# (team_name={team}, run_in_background=true) to pre-fetch research. Full
# protocol + context-injection: core/config/conventions/agent-spawning.md.
#
# Team agents do READ-ONLY research. They MUST NOT invoke skills, write/edit
# files, call state-mutating scripts, or make git commits. Use
# build-agent-context.sh to inject primed context at spawn time; register via
# pending-agents.sh BEFORE dispatch (crash-safe staleness timeout).
#
# Curriculum gate: curriculum-contract-check.sh --action allow_multi_goal_parallelism
#   exit 0 → dispatch allowed; exit 1 → sync research instead.
# Prompt MUST specify: 10-minute hard limit (stop new work at 8m), read-only
# constraint, structured-findings report format.

# Misroute guard: catch skill-creation goals that arrived with skill: null
IF goal.skill is null AND goal.title matches (forge|create.*skill|make.*skill|skill.*creation):
    goal.skill = "/forge-skill"; goal.args = "list"

# Pre-apply consult gate (g-115-826, rb-987 / g-115-796 incident;
# WIDENED by g-115-2201 on 2026-07-14):
# When this goal's title or description references a framework-file path
# (core/, .claude/, world/conventions/, core/config/, SKILL.md, CLAUDE.md),
# emit an advisory-loud directive BEFORE the first Edit to surface
# guardrails/reasoning-bank entries that may contradict the spec.
# Triggers on ANY such goal — OWN-AUTHORED included. handoff_from is NOT a
# trigger; it is an ESCALATOR that makes the banner louder on an inherited
# spec (extra rb-987 hazard: a test suite pinning the spec pins its violation
# too). Silent when retrieval is ALREADY recorded for the goal — a gate that
# fires when satisfied is one the agent learns to ignore. Fail-open on
# env/path errors. The gate exits 0 unconditionally — it shifts the
# consult-before-edit discipline from after-the-fact learning-gate audit to
# before-the-fact directive but does not block the loop.
# SSOT for the predicate is the docstring in core/scripts/pre-apply-consult-gate.py
# (re-sync this comment when it changes; why: that docstring, g-115-4358).
Bash: bash core/scripts/pre-apply-consult-gate.sh <goal.id>

# Execute primary goal inline (host does ALL writing)
result = invoke goal.skill with goal.args

# Inner Refinement (Self-Refine, g-306-10): OPTIONAL, gated on goal.inner_refinement.
# ABSENT or null = OFF: no extra pass, no cost.
IF goal.inner_refinement is not null:
    Read core/config/execute-branches/inner-refinement.md and follow it (same-LLM
    critique and regenerate of `result`, clamped to INNER_REFINEMENT_MAX_ITERS_CAP = 5).
```

## Phase 4.04: Decision-Rule Application Counter (E8)

Rationale (WHY rule counters must be encoded and why idempotent-per-call): `core/config/rationale/aspirations-execute.md`

```
# Self-report: which Decision Rules in the retrieval manifest informed
# this execution? "Informed" means the agent reasoned about the rule
# BEFORE deciding the next step — not "the rule was visible in
# retrieval output." The encoded counter reflects ACTIONS taken on
# rules, not READS of them.

cited_rules_by_node = {}  # {node.file: ["IF X THEN Y", ...], ...}
For each tree node in the retrieval manifest:
    For each Decision Rule the agent CITED as informing execution:
        cited_rules_by_node.setdefault(node.file, []).append(rule_text)

IF cited_rules_by_node is non-empty:
    For each node_file, rule_list in cited_rules_by_node.items():
        Bash: echo '{"rules": <rule_list as JSON array>}' \
              | bash core/scripts/decision-rules-increment.sh \
                  --node-path <node_file>
        # Fail-open: a non-zero exit means no rule matched (the agent's
        # self-report misquoted the rule body). Log to execution-diary
        # but never block Phase 4.05.

# Skip entirely IF the agent did not cite any rule. Empty self-report is
# legitimate — many goals are mechanical and run without rule citation.
```

## Phase 4.05: Mid-Execution Drift Check (G4 / R11)

Runs only after a long execution. Its body, the drift re-retrieval and then the
Chunked-Encoding Producer (E13), lives in `core/config/execute-branches/long-execution.md`.

```
rd = Bash: bash core/scripts/retrieval-drift.sh --goal <goal.id> --query "{goal.category}" --result-chars <len(result.text or "")> --diary
IF rd.long:   # over 1800 s since the phase-start marker or 4000 result chars
    Read core/config/execute-branches/long-execution.md and follow both parts in order.
ELSE: pass    # short: drift unlikely
```

## Phase 4-post: Outcome Classification

Binary: routine (recurring + no findings) or deep (everything else). Gates
post-execution cognitive phases; does NOT affect execution itself.

```
outcome_class = "deep"   # default
Bash: outcome-class.sh --goal <id> --source <world|agent> --outcome <succeeded|failed> [--findings]
# --findings = the result produced actionable items or new information (your call).
# Routine only for a recurring goal that succeeded with no findings; a routine goal
# whose closes_knowledge_debt was cleared or whose node was touched today flips to
# deep (rb-245). Anything unread → deep. Take its outcome_class.
```

## Phase 4-chain: Episode Chain Protocol (MR-Search)

After Phase 4-post outcome classification, before proceeding to Phase 4.0/4.1,
check if this goal should be retried with accumulated reflection context.
Inspired by MR-Search (arXiv 2603.11327): chaining N attempts with structured
self-reflection between each episode enables the agent to learn *through*
failure within the same problem context.

Full pseudocode (chain_trigger determination, context-zone-overridden
max_episodes, structured mini-reflection schema, goal-state rewiring for
re-execution, and breadcrumb emission) lives in its own digest. Load
on-demand when a deep-outcome failure is the classification:

```
IF outcome_class == "deep" AND NOT goal_succeeded AND result NOT in (INFRASTRUCTURE_UNAVAILABLE, RESOURCE_BLOCKED):
    Bash: load-episode-chain-protocol.sh → IF path returned: Read it
    Follow the digest's chain_trigger + max_episodes + reflection steps inline.
ELSE:
    # No chaining — clear any stale episode_chain WM slot if it matches this goal.id
    Bash: episode-chain-step.sh clear --goal-id {goal.id}
```

GUARD: Never chain infrastructure failures — Phase 4.0 owns the blocker protocol.

## Phase 4.0: Structured SKIP Fast-Path (with Recovery Attempt)

Skills that SKIP at preflight return INFRASTRUCTURE_UNAVAILABLE or
RESOURCE_BLOCKED. `skip-fastpath-eval.sh` maps `goal.skill` to its
component via `agents/<agent>/infra-health.yaml`, runs ONE recovery probe via
`infra-health check`, and returns the decision.

```
Bash: bash core/scripts/skip-fastpath-eval.sh \
         --goal-skill {goal.skill} --skip-result {result} \
         [--retry-attempted]
Read JSON result:
  next_action = "RETRY"          → re-execute skill → return to Phase 4.0
  next_action = "PROVISION"      → invoke probe_data.provision_skill →
                                   branch on same_skill_recovery:
                                     same-skill + success → result = provision_result → Phase 5
                                     cross-skill + success → retry_attempted = true → re-execute
                                     fail → follow CREATE_BLOCKER protocol
  next_action = "CREATE_BLOCKER" → follow CREATE_BLOCKER protocol below
  next_action = "NO_COMPONENT"   → no skill_mapping entry; CREATE_BLOCKER
```

The script enforces the verify-before-assuming multi-signal requirement
internally (`signal_count` and `flags` fields). When it returns
CREATE_BLOCKER with `signal_count < 2`, add an alternative probe
(different tool / endpoint) before proceeding.

Execution-diary breadcrumbs (`decision`, `observation`, `failure` entry
types) are written at each branch — they surface in postcompact-restore
for debugging.

## CREATE_BLOCKER Protocol

Single source of truth for blocker creation. Invoked by Phase 4.0 (fast-path
SKIP), Phase 4.1e (unfixable infrastructure failure), and Phase 0.5b
(pre-selection sweep).

Orchestrated by `create-blocker.sh`, which runs (in order) wm-read dedup →
blocker-create-gate → conclusion-record → capability-gate →
aspirations-add-goal (unblocking goal) → wm-set(known_blockers). The LLM
still handles notification (forged-skill call) and the journal entry —
those actions are emitted in the script's `next_steps_for_llm` array.

```
Bash: bash core/scripts/create-blocker.sh \
         --failure-skill <skill> --failure-reason "<reason>" \
         --goal-id <id> --aspiration-id <asp-id> \
         --evidence '[...]' --probe-command "<exact>" \
         [--infra-health-check '{...}'] \
         [--schema-probe-evidence '{...}'] \
         --diagnostic-context '{...}' \
         --intended-participants agent
Read JSON: act on flags; for each entry in next_steps_for_llm, perform
the LLM-level action (notify user / journal entry).
```

Why two gates are non-negotiable: `blocker-create-gate.py` rejects four
structural failure modes — synthetic probe, single-signal negation,
statistical-without-schema-probe, infrastructure-without-health-check.
`capability-gate.py` matches `failure_reason` against agent-provisionable
capabilities to prevent unjustified `participants:[user]` routing.
Skipping either has historically produced false-positive blockers that put
the agent to sleep on non-problems.

Cross-references: `.claude/rules/capability-before-user.md`,
`.claude/rules/verify-before-assuming.md`,
`.claude/rules/probe-with-canonical-code-path.md`, `rb-226/246/258/245`.

## Phase 4.1: Post-Execution Guardrail Consultation + Error Response

After goal execution, consult learned guardrails and reasoning bank for
checks relevant to this goal's outcome. This is how the agent applies
lessons from experience — the specific checks are learned behaviors stored
in world/ (guardrails, reasoning bank), not hardcoded here.

For infrastructure goals, this enables learned behaviors to fire even when
the goal appeared to succeed. A "successful" goal can mask real infrastructure
errors that only guardrails know to check for.

Phase 4.1 does NOT fire guardrail checks on local/tooling errors: script
validation rejections, file not found in world/ or agent dir, build/compile errors during
code editing, or git failures.

Full pseudocode lives in `core/config/execute-protocol-digest.md` under
"Phase 4.1: Post-Execution Guardrails + Error Response"; the summary below
captures the control flow.

```
goal_succeeded = (result achieved verification.outcomes AND no errors/timeouts)
guardrail_found_issues = false
Bash: post-exec-consult.sh --goal <id> --outcome <succeeded|failed> --anticipation [--remote-call] [--no-wait]
# Works out involved_infrastructure (infra-health.yaml skill_mapping or
# category_mapping) and involved_testing, runs guardrail-check.sh --context
# <infrastructure|testing> --limit 25 --phase post-execution --type both for each,
# and with --remote-call (it deployed or called a remote service) the goal's ONE
# error check, `infra-health.sh error-check`, after 45 s on a failure.
# READ the matched rules (matched_count = total); never run an action_hint.
# A rule violated or an alert in error_check.output: guardrail_found_issues = true.
# rc 3 = a check could not run: run the named one by hand.
IF guardrail_found_issues OR (NOT goal_succeeded AND involved_infrastructure):
    # 4.1a ERROR ALERTS from that check; 4.1b CASCADE DETECTION: earliest = root
    #      cause, cascade_report {root_cause, cascade_effects, agent_observed_symptom, chain_summary};
    # 4.1c SEVERITY: confirmed_infrastructure | explicit_failure | soft_failure (no block);
    # 4.1d TRY FIX INLINE, ONE attempt; 4.1e COULDN'T FIX → load-create-blocker-protocol.sh
    #      with diagnostic_context = {error_alerts count, cascade_chain, attempted_fix}.
    # Exit paths (do NOT merge): NOT goal_succeeded → status pending, continue (skip 4.25-9);
    #   goal_succeeded + guardrail issue → fall through to Phase 4.25+.

# SAFETY: Guardrail findings override routine classification.
# Phase 4-post classified before guardrails ran — if guardrails found
# real issues, this IS new information regardless of skill result.
IF guardrail_found_issues:
    outcome_class = "deep"  # guardrail issues → override to deep

# ── Anticipation consumer (g-306-22 Phase C / design §4) — closes the Phase 3.96 loop ──
# No-op when no entry exists, so it is dormant exactly when Phase 3.96 is.
IF the consult's anticipation.state == "open", or "unread" and anticipated-failures-read.sh {goal.id} prints a record with outcome null:
    Read core/config/execute-branches/anticipatory-reflection.md § "Phase 4.1: anticipation consumer" and follow it.
```

## Phase 4.2: Post-Execution Domain Steps

```
# Load domain convention into context if not yet loaded (dedup).
Bash: paths=$(bash core/scripts/load-conventions.sh post-execution 2>/dev/null)
IF paths is non-empty:
    Read the file at the returned path

# Follow domain post-execution steps if convention exists.
# CRITICAL: Gate on file existence, NOT on load status. The convention is procedural —
# it must run every goal, not just the first time it's loaded into context.
Bash: source core/scripts/_paths.sh && test -f "$WORLD_DIR/conventions/post-execution.md" && echo "exists"
IF exists:
    Follow each Step in the convention, evaluating conditions against current goal context
    Collect results (external_changes, behavioral_observations)
    Pass collected results to Phase 4.5 for knowledge reconciliation
ELSE:
    # No domain post-execution convention exists (fresh agent). Nothing to do.
    external_changes = null
    behavioral_observations = null
```

## Phase 4.25: Archive Goal Execution Trace

SKIP if outcome_class == "routine". Otherwise:

**NOTE (rb-428 compliance gate)**: If you skip this step, `experience-staleness-check.sh`
will set `force_experience_archival` in working memory. The next iteration's precheck
Phase 0-pre2 (`aspirations-precheck/SKILL.md`) reads that sentinel and BLOCKS goal
selection until you compose the record retroactively. Drift is self-correcting within
one iteration — but composing it now, while context is fresh, avoids the retro-compose
tax.


```
# Bash-enforced write path (rb-428 / guard-365). The wrapper does the
# .md placement, JSONL append, schema validate, dedup, meta refresh,
# and emits stderr WARN on short trace (<200B) or short summary (<20
# chars) as drift signals. LLM residue: the reasoning trace content.

Write a reasoning-trace .md file to any path <trace-path>. Include tool outputs,
decisions, outcome, verification, surprises, and verbatim anchors (exact
technical values — error codes, limits, timeouts, paths+lines+commits,
latencies, API responses).

# skill_slug: goal.skill without its "/" and params (the Phase 4.28 rule), or "aspirations-execute" when the goal has no skill.
# No goal field is named skill_name_slug; an empty --skill-slug is refused (400 missing_param) and the trace is lost (g-374-599).
skill_slug = <goal.skill stripped of "/" and params> OR "aspirations-execute"

echo '<stdin-json>' | bash core/scripts/experience-archive-goal.sh \
  --goal {goal.id} --skill-slug {skill_slug} \
  --category {goal.category} --summary "<one-line summary>" \
  --trace-file <trace-path> --set-wm-ref
# <stdin-json> may include any subset of:
#   verbatim_anchors [{key, content}], tree_nodes_related[],
#   retrieval_audit{manifest_present, nodes_count, active_count, skipped_count,
#     utilization_fired, influence}, enabled_by[] (filled by 4.27 — leave []
#     here), reasoning_chain[], hypothesis_id, temporal_credit.
# The wrapper moves <trace-path> to canonical
# agents/<agent>/experience/<stored id>.md, where the stored id is
# exp-{goal.id}-{skill_slug}, date-suffixed by the endpoint on a re-run.
# --set-wm-ref sets WM active_context.experience_refs to that stored id and
# prints one line, not the record. rc 4: the record IS stored but the slot is
# not; run the hand command stderr names, and do NOT add the record again.
```

## Phase 4.26: Context Utilization Feedback

```
IF outcome_class != "routine":
    helpful_items = items that met structural helpfulness (referenced in
      execution commands/decisions/output OR matched in Phase 4.1)
    Bash: utilization-feedback.sh --goal {goal.id} --helpful "{comma-separated IDs}"
ELSE:
    # No manual call: --all-noise is LEGACY and the gate below BLOCKS it (g-370-58, 2026-11-20).
    # Retrieval informed nothing: pass --no-retrieval-applicable "<why>" on the FIRST state-update.
```

BACKSTOP (hot path): `iteration-close.sh`'s `_repair_utilization_pending` runs
inside `do_state_update` immediately BEFORE `phase-4-26-gate.sh`, applying
`--infer --confidence balanced` (falling back to `--all-unknown` on schema<2)
when this phase left `utilization_pending=true`. `do_learning_gate` calls the
same helper again as a no-op backstop for crash-resume paths.

BACKSTOP (direct-skill path only): the `utilization-gate.sh` PreToolUse[Skill]
hook covers `Skill(aspirations-state-update)` invocations that bypass
iteration-close. It does NOT cover the Bash hot path — a PreToolUse[Skill]
matcher structurally cannot (g-115-3123).

phase-4-26-gate is ARMED: a backstop-only close (all_noise, all_unknown, infer with 0
helpful) halts state-update until the LLM attests with --helpful or passes
`--no-retrieval-applicable "<reason>"` to iteration-close.sh or recurring-close.sh.

MR-Search reflection-quality tracking: helpful items with `source_reflection_id`
write positive downstream signal to `meta/reflection-strategy.yaml →
reflection_quality_log`.

## Phase 4.27: Causal Enabler Scan (MR-Search Temporal Credit)

```
IF outcome_class != "routine" AND goal_succeeded:
    FOR EACH active item from retrieval_manifest that met structural helpfulness:
        item_source_goal = item.source_goal or item.source
        IF item_source_goal:
            # Resolves the enabler record (never a constructed "exp-{id}", g-115-4924),
            # counts the goals between, appends the edge once; a skip names its reason.
            # Why: core/config/rationale/enabled-by-id-resolution.md
            Bash: causal-enabler-link.sh --goal {goal.id} --source-goal {item_source_goal}
```

## Phase 4.28: Skill Co-Invocation Logging

```
# goal.skill (minus "/" and params) + skills the gate logged since phase-4 start; logs at 2+.
# Unlogged: a skill followed from context with no new Skill call.
Bash: skill-coinvoke-goal.sh --goal {goal.id} --skill "{goal.skill}"
```

## Phase 4.5: Knowledge Reconciliation Check

After executing a goal, check if the knowledge that informed it needs updating.
This closes the loop: knowledge -> action -> knowledge update.

### Cooperative Stop-Check (runs first)

If `/stop` fired during primary execution, commit/push (Phase 4.2) has already
completed — no uncommitted changes at risk. Reconciliation is defer-safe:
stale nodes get caught by the next session's reconciliation pass or by
`/reflect --curate-memory`. Skip this phase so the iteration reaches
Phase 8-stop faster. `iteration-close.sh --phase verify` and `--phase
state-update` still run afterwards in the orchestrator — they are the
mandatory obligations, they are fast, and Phase -1.4 of the next iteration
then invokes graceful-stop for clean finalization.

INVARIANT (do not reorder): this check must stay ABOVE the Reconciliation
block. The whole point is to skip reconciliation under stop. Do NOT also
skip Phase 4.6 — board post is one shell call and is worth keeping.

```
Bash: `session-signal-exists.sh stop-requested`
stop_pending = (exit 0)
IF stop_pending:
    Bash: echo "COOP_STOP: Phase 4.5 reconciliation skipped — /stop pending; verify + state-update still run via iteration-close"
    echo '{"entry_type":"observation","goal_id":"<goal.id>","content":"coop-stop: Phase 4.5 reconciliation skipped; commit/push already done in 4.2; graceful-stop finalizes on next iteration"}' | bash core/scripts/execution-diary.sh append
    PROCEED directly to Phase 4.6 — skip the Reconciliation block below
```

### Reconciliation (runs when stop NOT pending)

```
# Most-retrieved nodes first: more impact if wrong
IF external_changes OR a hypothesis was CORRECTED:
    Bash: high-retrieval-nodes.sh --top 10   # deduped tree_nodes_related
    high_retrieval_nodes = its nodes, in order
    Prioritize these nodes in the reconciliation scan below

IF external_changes:  # Set by Phase 4.2 domain steps (concrete detection, not assumed)
    tree_nodes_used = primary_nodes read during intelligent retrieval (from Phase 4)
    IF tree_nodes_used is non-empty:
        For each node_key in tree_nodes_used:
            Read the node's .md file (brief scan, not deep read)
            Ask: "Does this node still accurately reflect reality after what I just changed?"
            IF node is stale or contradicted:
                IF quick fix (< 3 sentences): update node now, set last_update_trigger:
                    {type: "reconciliation", source: goal.id, session: N}
                ELSE: echo '{"node_key": "<node_key>", "reason": "<reason>", "source_goal": "<goal.id>", "priority": "medium", "created": "<today>"}' | Bash: wm-append.sh knowledge_debt

ELIF goal resolved a hypothesis with outcome CORRECTED:
    # Corrections mean our knowledge was WRONG — high-priority reconciliation
    affected_nodes = nodes from retrieval context matching goal.category
    For each affected node:
        IF outcome contradicts node content → reconcile immediately or log HIGH debt
        IF outcome refines understanding → update confidence, add compressed insight
```

### Probe-Outcome Surprise Detection (E7)

Runs IN ADDITION to the two branches above, and only when Phase 4's primary action
invoked a canonical probe (a script that reads external system state) whose output
may diverge from the values the tree documents.

```
IF no probe was invoked this Phase 4: SKIP this sub-section entirely.
ELSE: Read core/config/execute-branches/probe-outcome-surprise.md and follow it.
```

### Phase 4.6: Post Findings to Board

After goal execution and knowledge reconciliation, post notable findings:

```
IF goal produced actionable findings OR hypothesis was resolved:
    summary = one-line summary of what was learned or accomplished
    echo "${summary}" | Bash: board-post.sh --channel findings --type finding --tags <goal.category>
```

Skip for routine/maintenance goals that produce no new knowledge.

### Phase 4.7: Full-Suite Test Recommender (g-115-858)

Advisory banner that detects code changes from this goal (Mind framework
under `core/scripts/`, `mind_api/src/`, `.claude/skills/`, `.claude/rules/`,
`core/config/`, AND product workspace under `AGENT_WRITE_PATH`) and
recommends the appropriate full-suite test commands BEFORE the orchestrator
hands control to Phase 5 verify.

Rationale (WHY advisory posture not hard-block, and origin incident): `core/config/rationale/aspirations-execute.md`

```
# Skip for routine outcomes — rule scope is deep code closures only.
IF outcome_class != "routine":
    Bash: bash core/scripts/full-suite-recommender.sh <goal.id> --outcome-class <outcome_class>
    # Banner names recommended invocations per detected file category.
    # The LLM SHOULD run the recommended commands before Phase 5 verify
    # if "all tests pass" is going to appear in the verify narrative.
    # Skip only if the changes are clearly non-behavioral (pure narrative
    # in a SKILL.md, rule wording without companion script wiring, etc).
```

## Batched Execution

Batched execution is RARE: it runs only when `batch_mode` is true. Default is single-goal.

```
IF batch_mode AND more goals in batch:
    Read core/config/execute-branches/batched-execution.md and follow it
    (each batched goal completes full Phase 5-8 before the next starts).
Bash: echo "aspirations-execute phase documented"
```

## Chaining

- **Called by**: `/aspirations` orchestrator (Phase 4, every iteration)
- **Calls**: `aspirations-update-goal.sh --source`, `aspirations-add-goal.sh --source`, `load-conventions.sh`, `load-tree-summary.sh`, `retrieve.sh`, `tree-update.sh`, `guardrail-check.sh`, `infra-health.sh`, `experience-add.sh`, `wm-set.sh`, `wm-read.sh`, `board-post.sh`, `skill-relations.sh`, `build-agent-context.sh`, `curriculum-contract-check.sh`, `pending-agents.sh`

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
Phase 4.6 ends with tool calls (aspirations-update-goal.sh, experience-add.sh). Never
end with a text "Output:" block; the final Bash or Skill invocation must be last.
