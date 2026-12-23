---
name: aspirations-learning-gate
description: "Enforces learning obligations inside the aspirations loop: the learning gate, retrieval gate, meta-learning signal, periodic reflection cadence, conclusion audit, and batch reflection. Use whenever a goal completes and the loop must verify that encoding, retrieval, and reflection actually happened before moving to the next goal. Catches sessions that ship commits without producing tree encodings or hypothesis resolutions. Internal sub-skill — never invoke directly."
user-invocable: false
parent-skill: aspirations
conventions: [aspirations, tree-retrieval, retrieval-escalation, goal-schemas, working-memory]
minimum_mode: autonomous
execution_history:
  total_invocations: 0
  outcome_tracking:
    successful: 0
    unsuccessful: 0
    success_rate: 0.0
  last_invocation: null
revision_id: "skill-bootstrap-aspirations-learning-gate-634fc1"
previous_revision_id: null
---

# /aspirations-learning-gate — Obligation Enforcement Gates

**CRITICAL**: This is the obligation enforcement sub-skill. It prevents the loop from
continuing without learning. If this sub-skill is skipped, knowledge debt accumulates
and the agent drifts into "busy but not learning" mode.

## Abbreviation Policy

Mandatory writes: `core/config/obligation-schema.yaml` → `obligations.learn`.
Only `context_budget.zone == tight` (distance to autocompact) permits it.
Before abbreviating, `Bash: obligation-abbreviate.sh --obligation learn --condition <tight>`.
It checks the claim against what the learning-gate audit (Phase 9.5d) will read and
prints the journal lines to write into this iteration's journal entry, in order
(the claim, then for the tight zone the banner line verbatim), plus `minimum_inline`.
Exit 3 = not allowed: run this Skill in full.
Then satisfy `minimum_inline`. Phase 9.5d (below) audits the PREVIOUS iteration's
claims; 3+ false ones in a session file one `Investigate: false-abbreviation-claims` goal.

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter.

## Inputs (from orchestrator)

- `goal`: The executed goal
- `outcome_class`: "routine" or "deep"
- `goals_completed_this_session`: Running counter (all goals)
- `productive_goals_this_session`: Running counter (productive outcomes only)
- `batch_mode`: Boolean (was this a batched execution?)
- `prefetch_goals`: Any pre-fetched research results
- `goals_since_last_tree_update`: From session_signals — encoding drift counter

## Outputs (to orchestrator)

- `all_gates_passed`: Boolean
- `meta_signals_captured`: Count of meta-learning signals

## Phase 9.5: Learning Gate

**For routine outcomes**: Explicit bypass — no tree encoding needed.

**For deep outcomes**: The loop MUST NOT continue without confirming learning occurred.

```
IF outcome_class == "routine":
    Log: "▸ Learning gate: PASS — routine outcome, no encoding needed"

ELIF outcome_class == "deep":
    # Deep tier: tree write should have happened inline. Verify it did.
    # Check 1: Was knowledge tree updated? (State Update Step 8)
    #   If no: complete it NOW — read _tree.yaml, find matching node,
    #   compress goal insight, edit node .md, propagate up chain.
    # Check 2: Was journal entry written? (State Update Step 7)
    # Check 3: Was working memory updated with goal context?

    Bash: wm-read.sh active_context --json
    # Verify active_context reflects current goal execution.

    # ── HARDENED ESCAPE HATCH ─────────────────────────────────────────
    # "No tree encoding needed" requires STRUCTURAL justification, not self-assessment.
    # Valid reasons: goal was blocked/skipped, goal produced <100 chars of output,
    #   or encoding was coordination-deferred (queued to prevent multi-agent overwrite).
    # Invalid: "findings already known", "nothing new" (for investigation goals).
    IF tree_was_NOT_updated:
        # Picks the related buffered observation (encoding_score >= 0.40, same
        # goal or category) and resolves its node: target_article, else the
        # category's registered node, never guessed. "deferred" = this goal's
        # encoding was coordination-deferred (not a learning failure).
        pick = Bash: encoding-force-pick.sh gate --goal {goal.id} --category "{goal.category}"
        IF pick.verdict == "deferred":
            Log: "▸ Learning gate: PASS — encoding queued (coordination deferred to prevent overwrite)"
        ELSE:
            IF pick.verdict == "force":
                Output: "▸ LEARNING GATE: rejected 'no insight' claim — {pick.count} high-value buffer items found for {goal.category}"
                IF pick.node is null: Output "▸ LEARNING GATE: {pick.node_reason}", then
                      core/config/conventions/category-registry.md "The node a step works on"; still none: skip the Edit
                Read pick.node.file
                Compress pick.top.observation into "Key Insights" section (1-3 sentences)
                Edit pick.node.file with updates
                # T21 PostToolUse hook auto-bumps last_updated — no explicit
                # `tree-update.sh --set last_updated` call required.
                Output: "▸ LEARNING GATE: forced encoding to {pick.node.key}"
            ELIF goal produced <100 chars of output OR goal.status in (blocked, skipped):
                Log: "▸ Learning gate: PASS — no encoding needed (insufficient output or blocked goal)"
            ELSE:
                Log: "▸ LEARNING GATE WARNING: no tree update despite substantive output — flagging as knowledge debt"
                echo '{"node_key": "general", "reason": "deep_outcome_without_encoding", "source_goal": "'"${goal.id}"'", "priority": "HIGH", "created": "'"$(date +%Y-%m-%d)"'"}' | Bash: wm-append.sh knowledge_debt
    # ── End hardened escape hatch ─────────────────────────────────────
```

## Phase 9.5a: Meta-Learning Signal Capture

One question: "Did the way I learned from this goal suggest a better procedure?"

```
IF meta_insight_detected:
    echo '{"date":"<today>","event":"meta_signal","goal_id":"<goal.id>",
           "insight":"<insight>"}' | bash core/scripts/meta-log-append.sh
```

## Phase 9.5b: Retrieval Gate (MANDATORY — runs for ALL outcomes)

Verify retrieval happened and utilization feedback completed.

**NOTE: `iteration-close.sh`'s `_repair_utilization_pending` handles the critical
path. It runs inside `do_state_update` immediately BEFORE `phase-4-26-gate.sh`,
and applies `--infer --confidence balanced` (falling back to `--all-unknown` on
schema<2) when Phase 4.26 left `utilization_pending=true`. This gate is a
secondary check that forces retroactive retrieval when retrieval itself was
skipped entirely; it calls the same helper again as a backstop, which
no-ops when state-update already cleared the flag.**

**The `utilization-gate.sh` PreToolUse[Skill] hook covers ONLY direct
`Skill(aspirations-state-update)` invocations — /boot, consolidation, and ad-hoc
callers that bypass `iteration-close.sh`. It does NOT and structurally CANNOT
cover the Bash hot path (measured 15 fires / 12,325 skill invocations across 5
agents; bravo 0 / 2,552). Any claim that the hook alone guarantees non-zero
utilization data on the loop path is false — g-115-3123.**

```
# body-aware (g-115-6653), goal-checked (guard-3968)
Bash: goal-retrieval-manifest.sh --goal-id {goal.id}   → r
IF r.state == "ok":
    IF r.utilization_pending:
        # 4.26 gate blocks bare --all-unknown; attest ids used
        Bash: utilization-feedback.sh --goal {goal.id} --helpful <ids used>
        Output: "▸ RETRIEVAL GATE: forced utilization feedback for {goal.id}"
    # else: already processed by Phase 4.26 or hook — pass
ELIF r.state != "unreadable" AND goal.category maps to existing tree nodes:
    # absent / other-goal: RETRIEVAL WAS SKIPPED ENTIRELY for this goal
    Bash: load-execute-protocol.sh → IF path returned: Read it
    Follow retrieval steps, then run Phase 4.26 utilization feedback
    Output: "▸ RETRIEVAL GATE: forced retroactive retrieval for {goal.id}"

# ── Memory-utility curation scan (advisory, cadenced — g-115-1468 / Phase 1d) ──
# HOT-PATH HOME: learning-gate-cadence.py (iteration-close.sh learning-gate).
# This SKILL.md is the full-protocol copy for /boot, consolidation, and edge
# cases — NOT the hot path; keep both in sync. The earn-the-keep KPI flip:
# weight "was this later retrieved AND useful?" over "how much did we write?".
IF goals_completed_this_session % 20 == 0:
    # Runs retrieval_utility_report.py over reasoning-bank + guardrails and
    # overwrites the memory_curation_candidates WM slot with the counts of
    # zero_hit_high_exposure (retrieved >=5x, never helpful: noise) and
    # never_retrieved (dead weight) plus the first 25 ids of each, per store,
    # for /reflect --curate-memory. Prints counts only.
    Bash: memory-curation-scan.sh
    # ADVISORY ONLY — NEVER auto-retire (guard-707): low times_helpful is usually
    # under-attestation, not zero value; retirement is a /reflect-gated decision.

# If goal genuinely has no matching tree nodes: pass silently.
```

## Phase 9.5-exp: Experience Archival Gate (MANDATORY for deep outcomes)

Verify Phase 4.25 experience archival completed for non-routine outcomes.

```
IF outcome_class == "deep":
    # Ask the experience STORE (keyed by goal), never the WM pointer (g-115-4876),
    # and branch on the parsed array, never rc (a miss also exits 0). On a miss
    # the script writes the recovery record to agents/<agent>/experience/ AND
    # calls experience-add.sh. The one-line outcome summary is yours.
    Bash: experience-gate.sh --goal {goal.id} --title "{goal.title}" \
        --category {goal.category} --summary "{outcome_summary}"
    verdict pass             → Log: "▸ Experience gate: PASS"
    verdict recovered        → Output: "▸ EXPERIENCE GATE CATCH: Phase 4.25 skipped for {goal.id} — recovery record written"
    verdict recovery_refused → Output: "▸ EXPERIENCE GATE: recovery refused — {detail}" (a worker
                               without the claim: report it, never retry from here)
    verdict read_failed      → Output: "▸ EXPERIENCE GATE: store unreadable — {detail}" (NOT a pass)
```

## Phase 9.5c: Unreflected Hypothesis Check (MANDATORY for all outcomes)

```
Bash: py -3 core/scripts/reflection-ownership-split.py --nudge
IF line starts "LLM-ACTION:": invoke /review-hypotheses --learn
# INFO line or none: nothing reflectable is yours (same reader as iteration-close)
```

## Phase 9.5d: Abbreviated-Obligation Audit (NON-BLOCKING)

Audit is performed by `abbreviated-obligation-audit.sh --apply`. The script
parses today's journal, regex-matches `OBLIGATION ABBREVIATED:` claims in
the current iteration's section, validates each against
`obligation-schema.yaml` + `iteration-checkpoint.json`, appends records to
`agents/<agent>/session/obligation-audit.jsonl`, and flags `threshold_breached`
when cumulative false claims reach the configured threshold.

```
Bash: bash core/scripts/abbreviated-obligation-audit.sh --apply
Read JSON result:
  flags = []:                              no false claims; proceed
  flags = ["false_claims"]:                false claim(s) this iter — log, continue (non-blocking)
  flags = ["false_claims", "threshold_breached"]:
                                           file ONE `Investigate: false-abbreviation-claims`
                                           goal if investigate_goal_already_exists is false
```

On `threshold_breached`, the LLM caller files the
`Investigate: false-abbreviation-claims` goal (script emits the flag; goal
creation stays with the LLM per the capability-before-user routing). Per-claim
detail is always logged to `agents/<agent>/session/obligation-audit.jsonl`
regardless of threshold state.

Why NOT read `agents/<agent>/session/context-budget.json` in the audit: it is
rewritten every statusLine fire. The banner line embedded in the journal
entry (captured AT claim time by `context-budget-banner.sh`) is the only
faithful claim-time capture. See rb-313, guard-301.

## Post-Batch Reflection (when batch_mode is true)

Quick structured pause after all batch goals complete:

```
1. What patterns or connections emerged across the batch goals?
2. Any surprises or corrections that should become hypotheses?
   → If yes: add to working memory encoding_queue
3. Any knowledge tree nodes that need reconciliation across batch findings?

echo '<observation_json>' | Bash: wm-append.sh sensory_buffer
If any surprise > 7: form session-level hypothesis via pipeline-add.sh
Time budget: 1-2 minutes, not a deep reflection.
```

## Phase 9.7: Periodic Reflection Checkpoint (every 5 goals)

```
IF goals_completed_this_session % 5 == 0:
    # 5-question inline pause:
    1. What patterns have I seen across the last 5 goals?
    2. Any recurring surprises or corrections? → pipeline-add.sh
    3. Any knowledge nodes growing stale? → wm-append.sh knowledge_debt
    4. Conclusion audit: scan conclusions slot for stale/weak judgments
    5. Encoding frequency check: how many goals since last tree update?

    # Q5 Encoding Drift Detector:
    # Uses the orchestrator's goals_since_last_tree_update counter (passed via inputs).
    # Also checks encoding_queue and sensory_buffer for accumulated unencoded items.
    IF goals_since_last_tree_update >= 3:
        Output: "▸ ENCODING DRIFT DETECTED: {goals_since_last_tree_update} goals without tree update"
        # Top item (encoding_score >= 0.40) across sensory_buffer + encoding_queue
        # and its node; with none, the script appends the HIGH knowledge_debt
        # entry (reason encoding_drift_checkpoint) itself.
        pick = Bash: encoding-force-pick.sh drift
        IF pick.verdict == "force" AND pick.node:   # never text-match the label
            Read pick.node.file
            Compress pick.top.observation into "Key Insights" section (1-3 sentences)
            Edit pick.node.file with updates
            # T21 PostToolUse hook auto-bumps last_updated.
            Output: "▸ ENCODING DRIFT RECOVERY: forced encoding to {pick.node.key} (score {pick.top.encoding_score:.2f})"
        ELIF pick.verdict == "force": Output "▸ ENCODING DRIFT: {pick.node_reason}: the item stays queued"
        ELIF pick.verdict == "debt_logged": Output: "▸ ENCODING DRIFT: no encodable items — logged HIGH-priority knowledge debt"

    # Q6: Tree growth check (are decompose candidates accumulating?)
    Bash: tree-read.sh --decompose-candidates
    IF candidates output is non-empty (at least 1 candidate):
        Output: "▸ TREE GROWTH CHECK: {len(candidates)} nodes ready for decomposition"
        Invoke /tree maintain
        Log: "TREE GROWTH: triggered /tree maintain from learning gate ({len(candidates)} candidates)"

    # Q4 Conclusion Audit Detail: `due` = open conclusions that block goals and
    # are past reverify_at; `weak` = open blocking ones with < 2 real signals.
    audit = Bash: conclusion-audit.sh audit
    FOR EACH conclusion IN audit.due:
        Run independent re-probe
        IF contradicts: Bash: conclusion-audit.sh resolve --id {conclusion.id} --outcome wrong --source "<what the re-probe showed>", then clear its blockers
        ELSE: Bash: conclusion-audit.sh extend --id {conclusion.id}   # +30 minutes
    FOR EACH conclusion IN audit.weak:
        Log: "WEAK CONCLUSION: '{conclusion.conclusion}' — {conclusion.real_signals} signal(s) but blocks {len(conclusion.blocks_goals)} goals"

    echo '<observation_json>' | Bash: wm-append.sh sensory_buffer
```

## Phase 9.8: Full-Cycle Reflection Obligation (every 15 productive goals)

Mandatory deep learning checkpoint that fires based on goal count, not goal selection.
This prevents full-cycle reflection from being perpetually deferred by higher-scoring
productive work in the goal selector.

```
# The script reads the threshold from meta/reflection-strategy.yaml →
# mode_preferences.full_cycle_cadence_goals (default 15) and, on a hit, does the
# team-aware deferral: another agent posted on the coordination board in the last hour.
Bash: reflection-obligation.sh --productive {productive_goals_this_session}
IF verdict == "defer":
    Log: "DEFERRED: full-cycle reflection — orchestrator agent active ({authors})"
ELIF verdict == "fire":
    Output: "▸ REFLECTION OBLIGATION: {cadence} productive goals reached — running full-cycle"
    invoke /review-hypotheses --learn   (catch up on unreflected)
    invoke /reflect --full-cycle        (patterns, calibration, strategy)
    Log: "OBLIGATION: full-cycle reflection after {productive_goals_this_session} productive goals"
```

## Pre-Fetched Research Application

```
IF prefetch_goals had agents dispatched:
    FOR EACH completed team agent research report:
        Store findings as pre-gathered context for the goal
        Execute goal with enriched context
        Run full Phase 4-9 cycle for each prefetched goal
    Shutdown team agents
    Bash: pending-agents.sh deregister-team --team "research-{session}"
```

## Loop Re-Entry (MANDATORY — last action of this skill)

After ALL gates and checks above are complete, this skill is the LAST phase of the
iteration. It MUST end with LOOP_CONTINUE to re-enter the aspirations loop.

```
# LOOP_CONTINUE: read-merge-write loop_state, then re-invoke the loop.
# This is the mechanical heartbeat — without this tool call, the session dies.
#
# READ-MERGE-WRITE, never a bare overwrite (g-115-1072). The bash gates
# (loop-state-bump-counters.py Phase 8; recurring-loop-state-mutate.py) are the
# SINGLE WRITERS for the counters + most signals — they wrote authoritative
# values to the WM FILE this iteration, invisible to the orchestrator's in-memory
# copy (synced at Phase -0.5). A bare `echo '<loop_state as JSON>' | wm-set.sh
# loop_state` from stale variables REVERTS them (goals_completed 47→46, dropped
# counted_goals). Slot-specific, so siblings like pending_phase_6_spark survive —
# the exact reversion signature. g-283 retired the per-iteration mirror but left
# THIS overwrite; this completes it. Same pattern as aspirations-all-blocked Step
# B3 and recurring-close.sh:166-170's documented contract.
Bash: wm-read.sh loop_state --json
merged = current_loop_state                  # fresh — carries bash-gate counters + signals
# g-115-1561: evolutions / last_evolution_at / alignment_check_at / touched are
# now BASH-OWNED (loop-state-bump-counters.py: --goal-id increments alignment +
# touched every close; --reset-alignment at aspirations-select; --evolution-fired
# at aspirations-evolve). They are NO LONGER overlaid here — overlaying the
# in-context copies would CLOBBER the bash writes (e.g. select fires
# --reset-alignment → disk=0 → iteration-close --goal-id → disk=1; a stale
# in-context overlay of 0 reverts it). The four were orphaned BECAUSE this
# LLM overlay was unreliable (zeta g-115-1557: touched=[] universally despite
# 68-76 goals); bash ownership is the fix. The circuit-breaker pair is bash-owned
# too (goal-failure-counter.sh, loop Phase 5.3/5.5): do not overlay it. Never
# replace merged.signals wholesale; write back the fresh read unchanged.
echo '<merged as JSON>' | Bash: wm-set.sh loop_state
Skill('aspirations') with args='loop'
```

NEVER end this skill with text output like "Returning to orchestrator."
NEVER skip the Skill() call. The orchestrator does NOT continue after this skill — 
control flows directly from here to the next iteration via LOOP_CONTINUE.

## Chaining

- **Called by**: `/aspirations` orchestrator (Phase 12, every iteration — last phase before loop re-entry)
- **Calls**: `wm-read.sh`, `wm-append.sh`, `meta-log-append.sh`, `pipeline-add.sh`, `pipeline-read.sh`, `load-execute-protocol.sh`, `experience-gate.sh` and `experience-add.sh` (Phase 9.5-exp), `/review-hypotheses --learn` (Phase 9.5c)
- **Returns**: Does NOT return to orchestrator — calls LOOP_CONTINUE directly
- **Reads**: Working memory, retrieval manifest, conclusions

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
Structurally safe: the terminal action is LOOP_CONTINUE (Skill call to /aspirations
with args='loop'). Never add a text summary after LOOP_CONTINUE.
