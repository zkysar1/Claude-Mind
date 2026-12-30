# Phase 4 Execution Protocol Digest

Compact reference for post-compaction re-reads. Full protocol with detailed schemas,
CREATE_BLOCKER, Cognitive Primitives, and edge cases:
`.claude/skills/aspirations-execute/SKILL.md`

Conventions: aspirations, pipeline, experience, tree-retrieval, goal-schemas, infrastructure, reasoning-guardrails

## Inputs (from orchestrator)

- `goal`: Selected goal object from Phase 2
- `aspiration_id`: Parent aspiration ID
- `source`: Queue origin (`"world"` or `"agent"`) — pass `--source {source}` to all `aspirations-*.sh` calls
- `batch_mode`: Boolean (from Phase 2)
- `outcome_class`: Set by Phase 4-post after execution

---

## Preamble: Cost-Ordered Preconditions

Check local/cheap preconditions (timestamps, git log, file existence) BEFORE expensive retrieval. (guard-009)

## Phase 3.9: Pre-Execution Domain Steps

```
Bash: ${ENV_PREFIX} bash core/scripts/execute-open.sh --goal {goal.id} --source {source} [--tree-summary if no ENV_PREFIX]
# each line: SKILL Phase 4-pre
IF it printed PRE-EXECUTION: follow those steps; a SKIP → skip goal, goto Phase 7.
```

## Phase 4: Mark In-Progress

```
# status in-progress and `started` ride the claim's --start (g-374-495, g-115-10090); a cross-agent claim stays pending (rb-3673). Write neither.
```

## Intelligent Retrieval Protocol (Steps 1-5c)

```
Output: "▸ Intelligent retrieval: scanning knowledge tree..."

# Step 1: Tree index, unless 3.9 said skip
Bash: load-tree-summary.sh → Read any path it prints

# Step 2: Reason about goal needs
Given goal description, skill, category, verification:
- Which tree summary nodes are relevant? Use tree-find-node.sh for concept→node
- Identify: primary_nodes (must read), secondary_nodes (might need), experience_categories

# Step 3: Read tree node .md files (effort-gated)
IF effort_level in ("minimal", "standard"):
    # Decision Rules + Verified Values only: add --active-content to Step 4's call; its
    # `active` lists one row per key in order (an error row names why). No `active` list:
    Bash: tree-read.sh --active-content {primary_nodes, comma-joined}
FOR EACH node_key in primary_nodes:
    Use its active_content when not null (saves context on routine goals);
    else (null, an error row, or "full" effort): Read {node.file}
Output: "▸ Tree nodes: {keys} ({N} loaded, {A} active-only)"

# Step 4: Supplementary stores, plus Step 3's bump and Step 4b's match, in one call
Bash: execute-retrieve.sh --goal {goal.id} --source {source} --category {goal.category} --tree-nodes "{primary_nodes, comma-joined}" [--active-content per Step 3]
# Runs tree-retrieval-bump.sh, retrieve.sh --supplementary-only --goal, strategy-apply.sh; exit = retrieve.sh's.
# `retrieve`: reasoning_bank, guardrails, pattern_signatures, experiences (it wrote
# retrieval-session.json, fired Step 4a's hook). bump_rc 3 = some keys not_found, 4 = unknown: do not
# resend. A null part was not read (see `errors`).
Output: "▸ Supplementary: {N} reasoning, {N} guardrails, {N} patterns, {N} experiences"

# Step 4a: Shared-commons retrieval — Pattern B hook slot `commons-retrieval` (g-335-211)
# Steps 3-4 read only THIS world's own stores. This slot lets a domain that participates
# in a SHARED cross-world commons pull from it too, so agents build on what other agents
# and other worlds already learned instead of re-deriving it. Core names the slot; the
# world convention (when present) names what to run. core/config/conventions/domain-hooks.md.
# MUST run AFTER Step 4 — retrieve.sh OVERWRITES retrieval-session.json wholesale, so a
# commons write placed earlier would be silently clobbered. The convention is responsible
# for merging under its OWN manifest key, never supplementary_detail (that key drives
# utilization counters keyed by LOCAL record id; a foreign signature is not a local record).
Bash: load-conventions.sh commons-retrieval → IF path returned: Read it
# Do not add a Bash: line here; retrieve.sh fires the hook (g-335-667).
# Why: core/config/rationale/aspirations-execute.md (Step 4a).
# The convention remains SSOT for the ARGUMENTS and verdict semantics.
# Verdict arrives on the STDERR of the Step 4 call (stdout stays pure JSON for parsers).
IF a verdict was printed:
    Report it per the convention's Step 2, then feed any DRAWN patterns into Memory
    Deliberation below alongside the local items (mark each ACTIVE or SKIPPED).
ELSE:
    # No domain commons hook (fresh world, or a world that shares nothing).
    # Nothing to do — Steps 3-4 already loaded every store this world has.

# Memory Deliberation: assess each supplementary item
FOR EACH item in reasoning_bank + guardrails + pattern_signatures + any patterns Step 4a returned:
    Mark: ACTIVE (will inform execution) or SKIPPED (not applicable)

# Step 4b: Strategy application (times_applied feedback, g-001-113 / g-001-117)
# Step 4's call ran strategy-apply.sh --goal {goal.id} --source {source} --increment: read
# `strategy` ({matched:[{id,...}], count}). strategy_rc 1 = goal unreadable: run by hand
# strategy-apply.sh --goal-category {goal.category} --goal-keywords "..." --increment
IF matched is non-empty:
    Output: "▸ Strategies applied: {count} ({comma-separated matched ids})"
    FOR EACH m in matched: briefly note how it shapes execution (one line)
ELSE:
    Output: "▸ Strategies: none applicable"   # `strategy` null: "not read ({errors.strategy})" instead

# Step 5: Evaluate sufficiency — read secondary_nodes if context insufficient
IF context insufficient: Read additional nodes, then Bash: tree-retrieval-bump.sh --keys {those keys, comma-joined}
# Tier 2.5 (routine since 2026-08-21): still insufficient after tree+codebase,
# or the subject may be owned by another deployment →
#   Bash: peer-retrieve.sh --json "{topic}"
# One cheap read-only call BEFORE any web search. Read the rc: only `empty` at
# `completeness: complete` (rc=0) licenses a negative; rc=3/partial means a
# lane was BLIND (retrieval-escalation.md Tier 2.5).

# Step 5b: Retrieval manifest (AUTO-GENERATED by retrieve.sh --goal)
# retrieve.sh auto-writes agents/<agent>/session/retrieval-session.json with tree_nodes_loaded,
# supplementary_items, counts, and utilization_pending: true.
# Optional enrichment: pipe deliberation details to wm-set.sh active_context.retrieval_manifest
# iteration-close.sh do_state_update repairs utilization_pending before the Phase 4.26
# gate, so feedback runs even if Phase 4.26 is skipped (g-115-3123).
# --infer counters fill only for goals that run Step 4 (g-001-122).
# Why: core/config/rationale/aspirations-execute.md (Step 5b).

# Step 5c: Articulate retrieval influence (MANDATORY)
IF active_items non-empty:
    influence_line = "{how active items inform execution}"
    Output: "▸ Retrieval influence: {influence_line}"
ELSE:
    influence_line = "none — executing without retrieved context"
    Output: "▸ Retrieval influence: none — executing without retrieved context"

# G10 / R12: persist the line to working memory so iteration-close.sh
# journal-append surfaces it in the journal entry. wm-set accepts bare
# strings — no JSON wrapping needed.
Bash: echo "{influence_line}" | bash core/scripts/wm-set.sh retrieval_influence_last
# Quoting note: prose influence lines should not contain literal $ or `
# characters (bash expansion). If they do, prefer a heredoc instead:
#   bash core/scripts/wm-set.sh retrieval_influence_last <<'EOF'
#   {influence_line}
#   EOF

# Step 5d: Tier-2 Codebase Probe (G19 — conditional)
# When goal metadata names a concrete target, probe it BEFORE execution
# so the agent enters Phase 4 with first-hand knowledge of the artifact.
# Closes the gap detected post-hoc by aspirations-learning-gate Phase 9.5b
# escalation-quality check (lines ~161-167 of that SKILL.md).
IF goal.primary_action OR goal.description names a concrete file path or script:
    Read that file (or the relevant section if large)
ELIF goal.primary_action OR goal.description references a subsystem without naming a file:
    Grep for the subsystem's key identifiers (function names, class names, config keys)
    Read the top hit if unambiguous
# Skip silently when goal metadata contains no concrete target reference.
# This is a retrieval enrichment step, not a gate — never blocks execution.

# ── Step 5e: Gate D commons-pattern injection (DORMANT — DEFAULT OFF) ──────
# GATE-INTEGRITY (methodology 9.5): omni-blessed seam; agents MUST NOT modify.
# Added to this digest 2026-06-11 (omni) — the seam originally lived only in the
# full SKILL.md, which this digest supersedes at runtime; first pilot goal
# (g-250-120) produced an orphan OUTCOME with no ASSIGNMENT as a result.
Bash: gate_d_status = bash core/scripts/gate-d-check.sh
IF gate_d_status == "on":
    Bash: gate_d_json = bash core/scripts/gate-d-inject.sh             --goal-id "{goal.id}"             --goal-text "{goal.title}. {goal.description[:500]}"             --category "{goal.category}"
    Parse gate_d_json -> arm, status, assignment_hash, patterns, patterns_injected,
          pattern_signatures, injection_tokens, retrieval_precision, corpus_size, corpus_source
    # SINGLE-BLIND: arm B + status "injected" ONLY — emit each pattern under the
    # NEUTRAL heading below. NO "arm" / "Gate D" / "experiment" / "commons" token
    # may appear in the execution context or any narration of this step.
    IF arm == "B" AND status == "injected":
        FOR index, p IN enumerate(patterns, start=1):
            Output (into execution context, before goal.skill runs):
              "-- SUPPLEMENTARY REFERENCE PATTERN ({index}/{patterns_injected}) --"
              "Context:  {p.context}"
              "Approach: {p.approach}"
              "Lesson:   {p.lesson}"
    # arm A / no_patterns / error: COMPLETE no-op.
    # ASSIGNMENT telemetry — ONE line, append-only, BEFORE execution:
    assignment_record = {
        "record_type": "assignment", "goal_id": goal.id,
        "aspiration_id": goal.aspiration_id, "agent": "$MIND_AGENT",
        "world": "$GATE_D_WORLD", "arm": arm, "assignment_hash": assignment_hash,
        "injection_status": status, "patterns_injected": patterns_injected,
        "pattern_signatures": pattern_signatures, "injection_tokens": injection_tokens,
        "retrieval_precision": retrieval_precision, "goal_category": goal.category,
        "estimated_depth": ("deep" if goal is substantive else "routine"),
        "excluded": (status == "error"), "corpus_source": corpus_source,
        "corpus_size": corpus_size, "experiment_version": "gate-d-v1",
        "timestamp": "$(date +%Y-%m-%dT%H:%M:%S)"
    }
    Bash: append the one-line assignment_record JSON to
          agents/$MIND_AGENT/session/gate-d-telemetry.jsonl
    # Diary breadcrumb (single-blind: NO status/arm — marker only, prevents re-run):
    Bash: echo '{"entry_type":"observation","goal_id":"{goal.id}","content":"step-5e context preparation complete"}' | bash core/scripts/execution-diary.sh append
# IF gate_d_status == "off" (DEFAULT): skip entirely — zero overhead.
# ── End Step 5e ─────────────────────────────────────────────────────────────
```

# Pre-apply consult gate (g-115-826 / g-115-2203; WIDENED g-115-2201) — pre-hoc
# consult-before-edit forcing banner for framework Applies. Fires on ANY goal
# referencing a framework path or bare framework filename, OWN-AUTHORED INCLUDED;
# handoff_from is NOT a trigger, only an ESCALATOR that makes the banner louder on
# an inherited spec. Silent once retrieval is recorded for the goal. The post-close
# drift gate pre-apply-consult-drift-gate.py keys on work_class instead, so it also
# catches framework goals that never name a file. Exits 0 unconditionally (advisory,
# fail-open). Predicate SSOT is the pre-apply-consult-gate.py docstring — do not
# re-state it here with a line-number citation; the previous version of this comment
# kept the pre-widening predicate for 17 days and manufactured g-115-4358. MUST be wired
# HERE, not only in aspirations-execute/SKILL.md — this digest IS the
# documented hot path (post-compaction re-reads load it, NOT the full SKILL.md),
# so a gate present only in the SKILL.md never fires on the hot path
# (g-115-2203 finding). Parity asserted mechanically by /verify-learning.
Bash: bash core/scripts/pre-apply-consult-gate.sh {goal.id}

Execute primary goal: `result = invoke goal.skill with goal.args`

PLAN FROM AN EMPTY BOARD (g-375-65): a plan tool (update_plan, TodoWrite) holds ONE goal's
steps. If a plan from an earlier goal is still there, clear it (send an empty plan) in this
goal's first response, before this goal's own plan if it needs one. Leaving old steps out is
not enough: a harness may restore done steps it had folded, and the plan then grows every goal.
# Rationale (WHY clear first, and the measurement): core/config/rationale/plan-per-goal.md

## Outcome Classification (Binary)

```
outcome_class = "deep"  # default: immediate tree encoding
Bash: outcome-class.sh --goal <id> --source <world|agent> --outcome <succeeded|failed> [--findings]
# routine: recurring, succeeded, no findings (your call), no debt override. Else deep.
```

## Phase 4.0: SKIP Fast-Path

If skill returns INFRASTRUCTURE_UNAVAILABLE or RESOURCE_BLOCKED:
1. Probe via `infra-health.sh check {component}` — if ok, retry once
2. If provisionable: invoke provision_skill, retry if different from goal.skill
3. If recovery fails:
   → CREATE_BLOCKER: `echo '<goal-json>' | bash core/scripts/aspirations-add-goal.sh --source {source} <aspiration_id>`
   → `Bash: aspirations-update-goal.sh --source {source} <goal-id> status pending`
   → continue

## Phase 4.1: Post-Execution Guardrails + Error Response

```
guardrail_found_issues = false
Bash: post-exec-consult.sh --goal <id> --outcome <succeeded|failed|any> --anticipation --post-execution [--remote-call] [--no-wait]
#   Runs guardrail-check.sh --context <infrastructure|testing> --limit 25 --outcome <o>
#   --phase post-execution --type both for each context that applies (the script says why).
#   succeeded = the primary action worked; failed = it did not; any = match both.
#   --remote-call (deployed or called a remote service): the goal's ONE error check, never
#   mid-goal; 45 s first on a failure, skipped by --no-wait when alerts are confirmed.
Read the returned rules (matched_count = total); NEVER run an action_hint
# Rationale (WHY no action_hint is run): core/config/rationale/guardrail-hint-loop.md
IF a rule is violated or error_check.output shows an alert: guardrail_found_issues = true

IF guardrail_found_issues OR (goal failed AND infrastructure):
    4.1a: Error alerts: the error-check output above
    4.1b: Cascade detection — sort by time, earliest = root cause
    4.1c: Severity: confirmed_infrastructure | explicit_failure | soft_failure
    4.1d: Try inline fix from knowledge tree/reasoning bank/experience
    4.1e: If not fixed → CREATE_BLOCKER:
          echo '<goal-json>' | bash core/scripts/aspirations-add-goal.sh --source {source} <aspiration_id>
    IF goal failed:
        Bash: aspirations-update-goal.sh --source {source} <goal-id> status pending
        continue (skip Phases 4.25-9)

IF guardrail_found_issues: outcome_class = "deep"  # override routine
```

## Phase 4.2: Domain Post-Execution Steps

```
# Phase 4.1's post_execution answers this (path: Read it; null: in context).
# Only if that key is missing or reads exists null, this one call:
Bash: source core/scripts/_paths.sh && test -f "$WORLD_DIR/conventions/post-execution.md" && echo exists && bash core/scripts/load-conventions.sh post-execution
IF exists: Read the path it printed, if any; follow steps, collect external_changes + behavioral_observations
```

## Phase 4.25: Experience Archival (SKIP if routine)

```
IF productive:
    # Dated id (g-115-1915): a static exp-{goal}-{slug} id collides on any
    # re-execution of the same goal+slug and the add endpoint 409s, losing
    # the trace. Date-suffix by default; append -2/-3 on same-day re-runs.
    # (The archive-goal ENDPOINT auto-uniquifies server-side; the add path
    # uses the id verbatim, so compose it collision-free here.)
    experience_id = "exp-{goal.id}-{skill_slug}-{YYYYMMDD}"
    Write agents/<agent>/experience/{experience_id}.md (full trace)
    # WORKER BODY (g-306-418): this step is yours for a goal THIS Body holds
    # (claimed_by_sid == MIND_SID; the script exits 3 otherwise, an unreadable
    # claim included). Hypothesis resolution stays reducer-only. A cross-box worker
    # gets {"error":"no_claim"}: the add has relayed the record to the holder (reply
    # says RELAYED), do no more. Still write the exp_capture entry.
    # Why: core/config/rationale/aspirations-execute.md (Phase 4.25).
    echo '<experience-json>' | bash core/scripts/experience-add.sh --set-wm-ref
    # Include: goal_id "{goal.id}" (CANONICAL join key — the recurring-close 4.25
    #   canary and experience-read --goal match on goal_id, NOT source_goal;
    #   omitting it false-fires force_experience_archival, g-115-2511),
    #   type (REQUIRED — the add endpoint rejects the record without it; live
    #   values: goal_execution | reflection | hypothesis_formation. Measured
    #   g-115-4096: omitting it cost two validation_failed round-trips),
    #   category (REQUIRED — same validation; use the goal's category. Measured
    #   g-115-3515: one more round-trip from omitting it),
    #   summary (REQUIRED — same validation; one-sentence record summary.
    #   Measured g-356-18: a third round-trip from omitting it — this list is
    #   the required set: goal_id, type, category, summary),
    #   retrieval_audit, verbatim_anchors (each anchor is an OBJECT with
    #   "key"+"content" fields, not a bare string — also validation-enforced),
    #   content_path
    # --set-wm-ref sets WM active_context.experience_refs to the STORED id and
    # prints one line, not the record. rc 4: the record IS stored but the slot is
    # not; run the hand command stderr names, and do NOT add the record again.
```

## Phase 4.26: Context Utilization Feedback

```
# PRIMARY PATH (script-based — one command replaces the manual loop):
Bash: utilization-feedback.sh --goal {goal.id} --helpful "node1,node2,rb-001,guard-042"
# --helpful: comma-separated IDs of items that informed execution (others marked noise)
# IDs can be tree-node keys, reasoning-bank IDs (rb-NNN), OR guardrail IDs (guard-NNN).
# --all-helpful: uniform helpful classification.
# --all-noise: uniform noise classification (LEGACY — poisons times_noise on
#   unattested-but-relevant nodes; phase-4-26-gate BLOCKS a bare all_noise close too,
#   measured 2026-11-20 — pass --no-retrieval-applicable "<reason>" when nothing applied).
# --all-unknown: no-op on counters; clears utilization_pending. LAST RESORT:
#   phase-4-26-gate BLOCKS goal completion on bare all_unknown (measured
#   2026-09-29) — credit ids from the CURRENT manifest with --helpful instead
#   (see guard-7420: a mid-goal retrieve replaces the manifest).
# Reads retrieval-session.json, increments tree + supplementary counters, clears pending flag.
# Rationale (WHY tree-node times_noise saturates, by design): core/config/rationale/tree-node-utilization-counters.md

# BACKSTOP (hot path): iteration-close.sh _repair_utilization_pending runs inside
# do_state_update immediately BEFORE phase-4-26-gate.sh — --infer --confidence
# balanced, falling back to --all-unknown on schema<2 (g-115-3123).
# BACKSTOP (direct-skill path only): the utilization-gate.sh PreToolUse[Skill] hook
# covers Skill(aspirations-state-update) calls that bypass iteration-close. It does
# NOT cover the Bash hot path — a PreToolUse[Skill] matcher structurally cannot.
# The hook still flags backstop-only goals to force the LLM to attest or pass
# --no-retrieval-applicable (the hook itself is inert today — g-115-3113 — but
# phase-4-26-gate ACTIVELY BLOCKS a bare all_unknown close, measured 2026-09-29).
```

## Phase 4.5: Knowledge Reconciliation

```
IF external_changes (from Phase 4.2):
    For each tree node used in retrieval:
        If stale/contradicted: update now or log to knowledge_debt
ELIF hypothesis CORRECTED:
    Reconcile affected nodes (HIGH priority — knowledge was wrong)
```

---

## ═══ POST-EXECUTION OBLIGATIONS (Phases 5-12) ═══

After Phase 4.5 completes, close the iteration on the hot path the orchestrator
names: `core/config/aspirations-loop-digest.md` (the authoritative per-iteration
spec) and `aspirations/SKILL.md` § PER-ITERATION OBLIGATIONS. The mandatory
phases are `iteration-close.sh` calls, each with its residue from
`core/config/iteration-close-digest.md`. Writing a manual journal entry or WM
update does NOT satisfy them.

1. **Phase 5 VERIFY** ← MANDATORY: `Bash: iteration-close.sh --phase verify --goal {goal.id} --status ... --source ... --outcome {deep|routine}` + digest § VERIFY
2. **Phase 6 SPARK** ← IF productive: `Skill(aspirations-spark)` — pass goal, result, effort_level
3. **Phase 7 COMPLETION REVIEW** ← IF aspiration fully complete: `Skill(aspirations-complete-review)`
4. **Phase 8 STATE** ← MANDATORY: `Bash: iteration-close.sh --phase state-update ...` + digest § STATE-UPDATE
5. **Phase 9 EVOLUTION** ← IF cadence triggers fire: per orchestrator
6. **Phase 10 STOP CHECK**: the STATE line of `loop-tail.sh` (run at Phase 8-stop) — if not RUNNING, break
7. **Phase 11 MAINTAIN** ← MANDATORY: Working memory maintenance — sensory buffer aging, prune stale slots
8. **Phase 12 LEARN** ← MANDATORY: `Bash: iteration-close.sh --phase learning-gate ...` + digest § LEARNING-GATE, then `iteration-close.sh --phase productivity-check`

Recurring goals collapse Phases 5, 8 and 12 into one `recurring-close.sh` call
(see the orchestrator). The sub-skills `aspirations-verify`,
`aspirations-state-update` and `aspirations-learning-gate` are NOT a hot-path
fallback: invoking them here as well writes the goal's status, journal entry
and goals-completed count a second time. If
`iteration-close.sh` fails, fix the script. Exit 3 of `recurring-close.sh` is a
question, not a failure: do what it prints, then run the SAME call again, never
the single phases instead.

After Phase 4.5, the NEXT action must be the Phase 5 `iteration-close.sh --phase verify` call — not a journal write, not a WM update, not a stop check.
If ANY mandatory phase is skipped, output: `"OBLIGATION SKIPPED: {phase}"` before continuing.
