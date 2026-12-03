# State-Update Scripted Audit Pass (Steps 8.8-8.10) — Digest

Extracted from `.claude/skills/aspirations-state-update/SKILL.md` (g-115-7044).
That SKILL.md is on the always-loaded hot path and had grown to 72,080 B, past
the 65,536 B injection budget; this section was 19,891 B of it — 28% of the file
for a block the LLM needs only when it actually reaches Steps 8.8-8.10.

The content below is UNCHANGED from the SKILL.md. It is the authoritative spec
for the scripted audit pass; the SKILL.md now points here rather than carrying
it inline. Do NOT re-inline it — the reload cost is the whole point of the
extraction (same rationale as `aspirations-loop-digest.md` and
`iteration-close-digest.md`).

---

### Scripted Audit Pass (Steps 8.8-8.10)

`state-update-audit.sh run-all` runs velocity (8.8), backpressure (8.85),
temporal credit (8.9), and relative advantage (8.10) in one Python pass —
pure arithmetic, no LLM judgment. This is the ONLY path. The previous
toggle + LLM-fallback pseudocode was removed 2026-04-20 — the script is
the single source of truth. Any bug in `state-update-audit.py` MUST be
fixed in the script, not patched around by reintroducing a shadow LLM
path here.

Steps 8.5 (Actionable Findings Gate), 8.75 (Execution Reflection), 8.76
(Skill Quality), and 8.11 (Execution Feedback) stay on the LLM path —
those require judgment that `run-all` does not cover.

```
IF outcome_class != "routine":
    # LLM gathers four inputs from this iteration's state. These MUST be
    # passed — omitting any flag silently produces learning_value=0
    # (state-update-audit.compute_learning_value uses argparse defaults).
    # The script owns the arithmetic; the LLM owns the inputs.
    tree_updated    = true iff Step 8 wrote an insight node to the tree
    artifacts_count = count(reasoning_bank + guardrails + pattern_sigs created this iteration)
    encoding_score  = from Step 2.7 encoding gate if it fired, else 0.0
    findings_count  = count(Step 8.5 Actionable Findings gated this iteration)

    Bash: bash core/scripts/state-update-audit.sh run-all \
        --goal {goal.id} \
        --outcome-class {outcome_class} \
        --category {goal.category} \
        --experience-id {experience_id} \
        [--tree-updated if tree_updated] \
        --artifacts-count {artifacts_count} \
        --encoding-score {encoding_score} \
        --findings-count {findings_count} \
        [--exploration if goal.execution_mode == "exploration"]
    # Reads the JSON. Flags to watch for (each prefixed by subcommand):
    #   velocity:impk_snapshot_failed  → meta-impk.sh unreachable; investigate stderr
    #   backpressure:rollbacks_applied → one or more meta-strategy fields
    #                                    auto-reverted — note in output
    #   backpressure:rollback_failed   → a revert did NOT land (meta-set refused it, or
    #                                    the dict/list read-back differed). rc=1; see
    #                                    rollbacks_failed[].error. rollback_history
    #                                    still claims it (g-115-10697)
    #   backpressure:rollback_skipped  → null prior on a non-numeric field (an add, not
    #                                    an edit): deliberately NOT reverted
    #   backpressure:check_failed      → meta-backpressure.sh unreachable; investigate stderr
```

```
# ── Step 8.86: Self/Program/Skill/Rule Evolution Backpressure ───────
# Per world/conventions/self-program-evolution.md
# Runs AFTER 8.10 (meta-strategy backpressure) and BEFORE 8.77.
#
# Re-samples the metric vector for every active evolution monitor
# (monitor_kind ∈ {self_evolution, program_evolution, skill_evolution,
#  rule_evolution}). Fires auto-rollback when consecutive_below_baseline
# crosses the per-kind regression_window. Fires graduation when
# consecutive_above_baseline crosses graduation_window.
#
# Skips entirely when outcome_class == "routine" — routine goals do not
# perturb the metric vector enough to be informative, and sampling on
# every routine iteration would flood the script. The §14.5 windows
# (6-15 iterations) are sized for deep/exploration iterations only.

IF outcome_class == "routine":
    SKIP silent

Bash: bash core/scripts/meta-backpressure.sh evolution-check
    # Returns JSON with:
    #   rollback_actions[]    → each: {revision_id, monitor_kind, file_path,
    #                                  worst_signal, worst_drop, rolled_back,
    #                                  rollback_error?}
    #   graduated[]           → each: {revision_id, monitor_kind, file_path,
    #                                  samples_collected}
    #   active_monitors_count → total post-check (rolled_back + graduated removed)
    #
    # If rollback_actions is non-empty: surface in iteration close output —
    # e.g., "ROLLBACK: skill_evolution {rev_id} reverted — worst signal
    # {worst_signal} dropped {worst_drop}". The rollback record is already
    # appended to the corresponding <kind>-evolution.jsonl by the engine.
    #
    # If subprocess fails (timeout, ImportError): log "WARN: 8.86 evolution-
    # check failed: {stderr}" and continue. NEVER block iteration close on
    # backpressure infra failure — the monitors will resume on the next
    # successful iteration.
```

```
# ── Step 8.77: User-Notable Event Push Classifier ────────────────────
# Proactive user notification on goal outcomes that cross a "user would
# want to know" threshold. Catches the gap Alpha named 2026-04-23:
# coordination-board updates flow constantly, but user-facing signal
# fires only via fresh-eyes-review (cadence 25) + blocker alerts +
# explicit invocations. No per-goal middle tier — until now.
#
# This step is a CLASSIFIER, not a new transport. Dispatch routes through
# the existing /notify-user skill (which owns self-identification,
# 30m same-subject dedup, email + fallback cascade, and
# wm.notification_log append). This step decides WHEN to fire; /notify-user
# decides HOW to deliver.
#
# Runs AFTER Step 8.76 (skill quality) and BEFORE Step 8.78 (fresh-eyes
# gate) — placed so reflection/quality outputs are in context but the
# more expensive fresh-eyes dispatch is still downstream.

# ── The decision is code (ported 2026-11-29) ──
# core/scripts/user-push-classify.py holds every decidable part of this
# step: the four skip conditions (routine, failed, blocker, user mute),
# the three triggers (shipped, resolved-long-blocker, recovered), the
# created_at None-guard on Trigger 2 (guard-420, rb-475) and the
# 3-per-rolling-hour rate cap. Pins: core/scripts/tests/
# test_user_push_classify.py. This step only gathers the inputs and
# sends what the script says to send. Do NOT re-evaluate the triggers
# here by hand — edit the script and its pins instead.
#
# User-only mute: the user can silence this step by writing the slot
#   bash core/scripts/wm-set.sh suppress_user_push true
# (clear with `... wm-set.sh suppress_user_push false` or wm-clear.sh).
# Intentionally has no programmatic writer — the agent must never
# auto-mute itself. Whitelisted in signal-lifecycle-gate.py phantom-reads
# CATEGORY 2.
#
# SINGLE SOURCE OF TRUTH for THIS AGENT'S per-hour push cadence:
# wm.notification_log (owned by /notify-user; written on successful send
# only). DO NOT introduce a parallel counter — dual stores drift. The
# FLEET-WIDE "was the user already told this?" question is a different
# store — world/notifications-sent.jsonl, written by email-send.sh and read
# by notify-user Step 1.7 — and is not a duplicate of this one.
#
# wm-read.sh is daemon-only, so the script reads nothing itself: read both
# slots here and pass the raw values in.
Bash: wm-read.sh suppress_user_push   → SUPPRESS (null when unset)
Bash: wm-read.sh notification_log     → NOTIFICATION_LOG (null when unset)
INPUT_JSON = {"outcome_class": outcome_class, "goal_succeeded": goal_succeeded,
              "goal": {"title": goal.title, "category": goal.category,
                       "created_at": goal.created_at},
              "insight_text": insight_text, "suppress_user_push": SUPPRESS,
              "notification_log": NOTIFICATION_LOG, "agent_name": AGENT_NAME}
Bash: printf '%s' "$INPUT_JSON" | bash core/scripts/user-push-classify.sh   → verdict

IF verdict.skip == "user_muted":
    Output: "▸ Step 8.77: suppress_user_push set (user-muted) — skipping classifier"
IF verdict.skip is not null:
    SKIP   # routine, not_succeeded, blocker and no_trigger skip silently

# Over-cap pushes are DROPPED, not queued. Rationale: a user-notable moment
# has decay — a push 6h later stamps the wrong time (rb-464 stale-narrative).
# Suppression surfaces in the iteration Output line only; do NOT write a
# shadow journal entry (orphaned — no index via journal-add.sh).
FOR t in verdict.suppressed:
    Output: f"▸ Step 8.77: user-push suppressed ({t.trigger_id}, rate cap) — {t.subject}"
FOR t in verdict.dispatch:
    # Canonical prose form per .claude/rules/forged-skill-resolution.md so a
    # domain-registered notify forge-override can intercept. /notify-user owns
    # 30m same-subject dedup AND the notification_log append — this step
    # decides WHEN, /notify-user decides HOW.
    Notify the user about {t.trigger_id} with category={t.category}, subject={t.subject}, message={t.message}.
    Output: f"▸ Step 8.77: user-push fired ({t.trigger_id}) — {t.subject}"

# ---- Future extensions (NOT shipped — documented for the next pass) ──
# Trigger 4: hypothesis-confirmed — requires /review-hypotheses integration
#            (read outcome + confidence from pipeline record resolved this
#            iteration).
# Trigger 5: participant-user-goal-created — requires a goal-creation delta
#            or a WM counter that aspirations-add-goal bumps when
#            --participants includes user.
# Either one lands in user-push-classify.py, with pins, not here.
```

```
# ── Step 8.78: Post-State-Update Fresh-Eyes Gate (guard-343 bash-enforced) ─
# Bash decides WHETHER (threshold gate), LLM decides WHAT (Skill dispatch).
# The gate fires only for deep outcomes with material core/ changes. See
# core/scripts/post-state-update-gate.sh for the threshold spec (core_files>=3,
# loc>=100, or new script in core/scripts). If the gate fires, the LLM
# dispatches /fresh-eyes-code on the returned file list. rb-393 + guard-343.

IF outcome_class == "deep":
    Bash: core/scripts/post-state-update-gate.sh deep
    gate_json = parse stdout as JSON
    IF gate_json.fired:
        Output: "▸ Step 8.78: fresh-eyes gate fired ({gate_json.reason})"
        Skill('fresh-eyes-code') with args: space-separated paths from gate_json.files
    # ELSE: silent pass — gate.reason already logged in gate_json for audit
# ELSE: gate is always false for routine — skip silently
```

```
# ── Step 8.11: Execution Feedback (Cross-Agent Goal Quality) ─────
# When executing a goal created by another agent, post structured quality
# feedback to world/board/feedback.jsonl. Creates a backward learning signal
# so the goal creator can improve future goal descriptions.
# See board.md Execution Feedback Schema for field definitions.

IF outcome_class != "routine" AND source == "world":
    # Determine who created the goal. `filed_by_agent` is the field that
    # actually carries the creating AGENT — measured 2026-08-11 (zeta)
    # over all 4,196 asp-115 goals: filed_by_agent 95.9% present and holding
    # real agent names (alpha 1148 / bravo 943 / zeta 912 / echo 482 /
    # foxtrot 381 / omni 103 / delta 47), `created_by` present on **0**, and
    # `discovered_by` present on 41.5% but holding a GOAL ID (85.9% match
    # `g-NNN-NN`; 0.5% look like agent names) — it is the goal that DISCOVERED
    # the work (sq-013 schema), never the author. So do NOT read discovered_by
    # as an agent: it names the wrong entity type.
    #
    # NOT a measured defect, and the distinction matters before anyone "fixes"
    # more than this line: the prior list read created_by -> discovered_by ->
    # unknown, which predicts feedback addressed to a goal id on the 41.5%.
    # That prediction was CHECKED and FALSIFIED — of 19 feedback posts in the
    # trailing 30 days, 18 are addressed to an agent and **0** to a goal id, so
    # the LLM path has been compensating for the stale list all along. This
    # edit removes the compensation burden; it does not repair broken output.
    goal_created_by = goal.get("filed_by_agent") or goal.get("created_by") or "unknown"

    IF goal_created_by != AGENT_NAME AND goal_created_by != "unknown":
        # Rate the goal on three dimensions (1-5 each)
        # Based on actual execution experience:
        clarity = <1-5: was the description clear and actionable?>
        scope_accuracy = <1-5: was the effort estimate right? 1=wildly off, 5=spot on>
        verification_quality = <1-5: were checks testable and sufficient?>
        friction = <"low"|"medium"|"high": overall execution friction>
        notes = <optional: what was missing or wrong — only if friction >= medium>

        feedback_json = {
            "goal_id": goal.id,
            "created_by": goal_created_by,
            "executed_by": AGENT_NAME,
            "clarity": clarity,
            "scope_accuracy": scope_accuracy,
            "verification_quality": verification_quality,
            "friction": friction,
            "notes": notes
        }

        echo '<feedback_json>' | Bash: board-post.sh --channel feedback \
            --type execution-feedback --tags "{goal.id},created_by:{goal_created_by}"
        Output: "▸ Execution feedback: clarity={clarity} scope={scope_accuracy} verify={verification_quality} friction={friction}"
```

```
# ── Step 8.12: Outcome-Observation Hook (Tranche C — rb-390) ──────
# Hook slot for domain-supplied outcome observation after state update. The
# process side (goals completed, productive_ratio) can inflate while nothing
# material moves; an outcome-observation convention PULLS evidence from the
# actual systems the work is supposed to affect, producing the process-vs-
# outcome divergence signal downstream consumers (agent-completion-report
# "Outcome Delta" section) report on.
#
# Pattern B hook slot (`outcome-observation`). See
# core/config/conventions/domain-hooks.md. Core names the slot, the world
# convention (if it exists) names what to run. Skipped for routine outcomes
# (the routine early-return above already returned). Fail-open — a missing
# or broken convention does NOT abort state-update.

IF outcome_class != "routine":
    Bash: paths=$(bash core/scripts/load-conventions.sh outcome-observation 2>/dev/null)
    IF paths is non-empty:
        Read the file at the returned path
    # Procedural convention — gate on file EXISTENCE, not load status.
    Bash: source core/scripts/_paths.sh && test -f "$WORLD_DIR/conventions/outcome-observation.md" && echo "exists"
    IF exists:
        # MECHANIZED, not prose (g-115-4879). This line used to read only
        # "Follow each Step in the convention." — and a hook whose invocation
        # is prose does not fire. Measured: core/logs/outcome-observation-runs.jsonl
        # was ABSENT on box A and independently on box B, on both boxes while
        # core/logs/ was live and writable, so this slot had never produced a
        # single audit entry on either.
        #
        # THE DEDUP GUARD IS LOAD-BEARING, NOT DEFENSIVE. iteration-close.sh
        # do_state_update also fires this hook (its own comment records that it
        # exists precisely because iteration-close BYPASSES this step), so the
        # two paths are normally mutually exclusive — but an LLM that invokes
        # this sub-skill DIRECTLY and then runs iteration-close would fire both,
        # running the collector twice per close. That duplicate-work regression
        # is exactly why the original remedy for this goal was retracted by its
        # own filer. Keying the skip on the box-local log's LAST entry makes the
        # two paths safe to coexist without either needing to know about the other.
        Bash: OBS_LOG="core/logs/outcome-observation-runs.jsonl"; \
              if [ -f "$OBS_LOG" ] && tail -1 "$OBS_LOG" | grep -q '"goal_id": *"{goal.id}"'; then \
                  echo "[8.12] already audited for {goal.id} this close (iteration-close hot path) — skipping"; \
              else \
                  bash core/scripts/outcome-observation-run.sh "{goal.id}" "{outcome_class}"; \
              fi
        Then follow any REMAINING Steps in the convention that the wrapper does
        not perform. Any step that fails SHOULD be logged and swallowed — never
        abort state-update.
    ELSE:
        # No domain outcome-observation convention exists (fresh agent).
        # Nothing to do — downstream Outcome Delta section will show
        # "no outcome signal configured" and consumers degrade gracefully.
```

