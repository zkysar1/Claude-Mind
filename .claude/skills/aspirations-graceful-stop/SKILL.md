---
name: aspirations-graceful-stop
description: "Handles the graceful-stop path for the aspirations loop: recovers in-flight iteration checkpoints, completes pending verify/state-update obligations, and runs the deferred stop sequence D1-D7. Use whenever {agent}/session/stop-requested is pending (Phase -1.4, or /start or /boot before the loop), or the loop needs to exit cleanly without dropping in-flight work. Internal handler, never user-invoked; the user-facing /stop command writes stop-requested which this handler then reads."
user-invocable: false
parent-skill: aspirations
conventions: [aspirations, compact-recovery, session-state]
minimum_mode: autonomous
execution_history:
  total_invocations: 0
  outcome_tracking:
    successful: 0
    unsuccessful: 0
    success_rate: 0.0
  last_invocation: null
revision_id: "skill-bootstrap-aspirations-graceful-stop-b5abe5"
previous_revision_id: null
---

# /aspirations-graceful-stop — Graceful Stop Handler

Detects `stop-requested` signal (set by `/stop`) and completes in-flight obligations
before running the full stop sequence. This ensures no learning is lost.

**Invocation contract.** The caller (Phase -1.4, `/start`'s hand-off, or the stop-pending
Bash hook) has verified `stop-requested` exists. This skill MUST
end its execution by returning control to the harness (not to the orchestrator) —
after the deferred stop sequence completes, state is IDLE and mode has been updated,
so neither the loop nor /boot may continue.

**Mode invariant.** This skill runs at the RUNNING→IDLE transition. D1 sets IDLE,
D7 sets the target mode. The `minimum_mode: autonomous` front matter is evaluated
at invocation time (before D1 runs), so the skill retains autonomous capabilities
through D7 even though agent-state changes mid-skill.

**Resume mode (`--resume`, FW-11 / g-317-09).** Autocompact can interrupt this
handler mid-sequence — most often during the long D4 consolidate. Because D1
flips agent-state to IDLE early, the aspirations loop then bails at its Phase
-1.5 state gate and never re-enters Phase -1.4 to re-detect `stop-requested`
(which D3 also clears), so the half-finished stop strands: consolidation/handoff
incomplete, agent-mode stuck at autonomous, `loop_state` lingering. To make this
recoverable, GS-0 writes a persistent `stop-checkpoint.json` sentinel that is
cleared ONLY at clean completion (D7, after the mode flip). Its presence is the detection signal:
the Session Start Protocol (CLAUDE.md, IDLE branch) probes
`stop-checkpoint.sh resume-needed` and, on a hit, invokes
`/aspirations-graceful-stop --resume`. The `--resume` path is identical to the
fresh path (GS-0 → GS-2) — every D-phase is idempotent (set-IDLE, clear-signal,
consolidation-precheck FAST-when-done, `rm -f`, set-mode), so re-running the
whole sequence is safe and correct. The only differences on `--resume`: (1) the
caller has NOT verified `stop-requested` (the checkpoint is the trigger instead),
and (2) GS-0 prefers the checkpoint's cached `target_mode` because D7 may have
already deleted `stop-target-mode` before the interruption. A resume-count
breaker (cap 3, in `stop_checkpoint.py`) stops auto-resuming a persistently
failing stop and surfaces it for manual intervention.

## Inputs

None mandatory. The skill reads directly from:
- the iteration checkpoint via `loop-state-save.sh read` (body-aware)
- `agents/<agent>/session/stop-target-mode` (MUST exist per invariant — see below)
- `agents/<agent>/session/latest-session-id`
- Session state via `session-state-*.sh`, `session-signal-*.sh`

## Outputs

No orchestrator return value. Control flow ends with the harness receiving the
stop-complete state. On re-entry, the agent is IDLE in the user-selected mode.

## Step 0: Load Conventions

`Bash: load-conventions.sh aspirations compact-recovery session-state`

Read only the paths returned (files not yet in context). If output is empty, all
conventions already loaded — proceed to next step.

## Phase GS-0: Cache Target Mode (race-safe pre-read)

Read `stop-target-mode` ONCE at entry and cache the value into the LLM's working
context as `target_mode` for use at D7. The file IS in `session-manifest.yaml`'s
`recovery_action: clear` list, which means it can be deleted mid-stop by:

- A parallel agent's SessionStart hook firing `recovery-gate.sh` →
  `session-manifest-clear.sh` (recovery-gate iterates ALL agents, not just the
  triggering one — Path B can fire on a different agent if its conditions match).
- An untraced race observed in alpha session-61 (2026-05-07): file existed at
  graceful-stop entry (`cat` returned "assistant"), then was missing 30+ bash
  calls later when D7 tried to re-read. Root-cause investigation deferred —
  see Investigate goal filed at the time of this skill change.

Caching at GS-0 makes D7 independent of the file's continued existence. One call
reads `agents/<agent>/session/stop-target-mode` once, defaults to "assistant" if it is
missing or empty and appends a `stop_target_mode_missing_at_gs0` desync-warning to
`agents/<agent>/session/desync-warnings.jsonl` (the violation stays visible; the stop
completes), takes the checkpoint's mode instead on `--resume` (D7 may have deleted the
file before the interruption), and writes the stop-checkpoint sentinel (FW-11 /
g-317-09: its presence = a stop is in progress; D7 alone clears it). The script's
docstring carries the reasons.

```
Bash: MIND_AGENT=<agent> bash core/scripts/stop-checkpoint.sh begin [--resume]
# It prints "▸ GRACEFUL STOP: target_mode = <m> (cached for D7)" and a JSON line.
# LLM: cache <m> as `target_mode` for D7 (only "assistant" or "reader"). IF the call
# fails, target_mode = "assistant" and the stop proceeds: a failed checkpoint degrades
# resume detection but must NEVER block the stop.
```

## Phase GS-1: Iteration Checkpoint Recovery

Output: "▸ GRACEFUL STOP: stop requested — checking for in-flight obligations..."

```
Bash: MIND_AGENT=<agent> bash core/scripts/stop-bounded.sh check
IF it printed BOUNDED (a host-served run that compacted during this stop, g-374-17021):
    # Load no skill here. A checkpointed goal with no completion evidence
    # (goal-completion-evidence.sh) goes back to pending and in_flight is cleared,
    # as in the stale branch below; clear the checkpoint. Then run the ownership
    # revert of the ELSE branch, and go to Phase GS-2.

ELIF (Bash: loop-state-save.sh read --with-age → ck) and ck.checkpoint is not null:
    checkpoint = ck.checkpoint
    # THIS Body's checkpoint (body_state_path). age_hours: last_updated, else
    # selected_at/started_at; null reconstructs rather than reverts.
    should_reconstruct = true

    IF ck.age_hours is not null AND ck.age_hours > 1:
        # EVIDENCE GATE — never revert a goal whose state-update already
        # set status to "completed". This is the fix for the bug where a
        # completed goal was reverted because the checkpoint timestamp
        # aged out. has_evidence := (status == "completed") — see
        # core/scripts/goal-completion-evidence.sh.
        Bash: core/scripts/goal-completion-evidence.sh {checkpoint.goal_id}
        evidence = parsed JSON
        IF NOT evidence.has_evidence:
            Output: "▸ GRACEFUL STOP: stale checkpoint (>1h, status={evidence.status}, no completion evidence) — reverting {checkpoint.goal_id} to pending"
            Bash: aspirations-update-goal.sh --source {checkpoint.source} {checkpoint.goal_id} status pending
            # Clear team-state in_flight on revert (g-284-03). Without this, a stale
            # phase=4 entry persists in team-state until manually cleared, mis-signalling
            # cross-agent claim conflicts on the partner-claim filter (aspirations-select
            # Phase 2). The script is idempotent — no-op if in_flight is already cleared.
            Bash: MIND_AGENT=<agent> bash core/scripts/team-state-clear-in-flight.sh --agent <agent>
            Bash: loop-state-save.sh clear --if-goal {checkpoint.goal_id}
            should_reconstruct = false
        ELSE:
            Output: "▸ GRACEFUL STOP: stale checkpoint (>1h) but status={evidence.status} (journal={evidence.journal_entries}, exp={evidence.experience_entries}) — reconstructing from phase_completed={checkpoint.phase_completed}"

    IF should_reconstruct:
        # Reconstruct goal context from checkpoint. goal_id is globally
        # unique; aspirations-query filters the field exactly.
        Bash: aspirations-query.sh --goal-field id {checkpoint.goal_id}
        results = parsed JSON array
        goal = first result where source == checkpoint.source
        outcome_class = checkpoint.outcome_class
        result = checkpoint.result_summary

        # Read sub-phase progress so the re-invoked verify skips already-passed
        # Q-checks. See core/config/conventions/compact-recovery.md
        # "Iteration Checkpoint phase_progress Field".
        prior_checks = checkpoint.phase_progress or {}

        # Forced reasoning-snapshot flush — the re-invoked verify needs a fresh
        # synthesis in context. Captures which phase is being re-entered and
        # which prior_checks are being respected (Layer 3 flush site 2, see
        # compact-recovery.md "Framework-Forced Write Sites").
        # Optional: agents MAY mirror this as a short musing on the reasoning
        # board channel for cross-agent visibility (see board.md "Casual
        # Reasoning Channel").
        echo '{
          "current_goal":"<goal.title> [<goal.id>]",
          "approach":"Graceful-stop re-invoke after interruption",
          "current_theory":"Resume from phase_completed=<checkpoint.phase_completed>; prior_checks=<keys of prior_checks>",
          "next_step":"Complete remaining obligations and run deferred stop sequence",
          "key_decisions_this_session":"<brief bullets from loop_state>",
          "trigger":"pre-stop-resume-auto"
        }' | bash core/scripts/reasoning-snapshot.sh write

        # Complete remaining obligations based on phase_completed
        IF checkpoint.phase_completed == "execute":
            Output: "  Completing verification..."
            Skill(aspirations-verify) with: goal, result, checkpoint.source, prior_checks
            Output: "  Completing state update..."
            Skill(aspirations-state-update) with: goal, result, session_count, outcome_class, checkpoint.source
        ELIF checkpoint.phase_completed == "verify":
            Output: "  Completing state update..."
            Skill(aspirations-state-update) with: goal, result, session_count, outcome_class, checkpoint.source
        ELIF checkpoint.phase_completed == "spark":
            Output: "  Completing state update..."
            Skill(aspirations-state-update) with: goal, result, session_count, outcome_class, checkpoint.source
        ELIF checkpoint.phase_completed == "state_update":
            Output: "  All critical obligations already complete"

        Bash: loop-state-save.sh clear --if-goal {checkpoint.goal_id}
        Output: "  Obligations complete."
ELSE:
    # No checkpoint — check for orphaned in-progress goals.
    # OWNERSHIP (g-115-5719; collapsed to ONE arm g-115-9717). Revert ONLY what
    # this Body can PROVE it owns: claimed_by_sid == our SID. There is no fallback
    # arm, so a projection missing the ownership keys reverts NOTHING instead of
    # everything, and the rule is branch-tested rather than prose that drifts.
    # --full is REQUIRED (guard-1424): the default projection returns six keys and
    # none of them is a claim field — exactly the degraded shape the gate reports.
    # Rationale (WHY one arm, not three): core/config/rationale/gs1-ownership-fail-closed.md
    Bash: bash core/scripts/aspirations-query.sh --goal-status in-progress --full \
            | bash core/scripts/gs1-ownership.sh
    decision = the printed JSON — revert[], sources{}, skip[], degraded, counts{}
    IF decision.degraded is true:
        Output: "  Ownership fields absent — reverted nothing: {decision.degraded_reason}"
    FOR EACH entry in decision.skip:
        Output: "  Skipped {entry.goal_id} ({entry.reason} — not ours to revert)"
    FOR EACH goal_id in decision.revert:
        Bash: aspirations-update-goal.sh --source {decision.sources[goal_id]} {goal_id} status pending
        Output: "  Reverted {goal_id} to pending (execution interrupted)"
    # Clear team-state in_flight on revert (g-284-03). Called unconditionally —
    # not per-goal, because in_flight holds at most one entry per agent. The
    # script is idempotent. Same rationale as the stale-checkpoint branch above:
    # stale phase=4 entries in team-state mis-signal cross-agent claim conflicts.
    # Skipped when no orphans are found (zero iterations of FOR EACH above means
    # no in_flight could have been set by this agent's last iteration anyway).
    Bash: MIND_AGENT=<agent> bash core/scripts/team-state-clear-in-flight.sh --agent <agent>
```

## Phase GS-2: Deferred Stop Sequence (D1-D7)

This replaces the old /stop steps 1-7. Runs here because mode is still
autonomous at entry, so consolidation can run with full permissions.

Output: "▸ Running stop sequence..."

**IMPORTANT — belt-and-suspenders MIND_AGENT prefix**: every script call in
D1-D7 below keeps its explicit `MIND_AGENT=<agent>` prefix, even where it
looks redundant.

```
# Rationale (WHY the prefix is not redundant): core/config/rationale/graceful-stop-agent-prefix.md
# D1: Set IDLE
Bash: MIND_AGENT=<agent> bash core/scripts/session-state-set.sh IDLE
# D2: Set stop-loop (allows the stop hook to pass on next fire)
Bash: MIND_AGENT=<agent> bash core/scripts/session-signal-set.sh stop-loop
# D3: Clear stop-requested
Bash: MIND_AGENT=<agent> bash core/scripts/session-signal-clear.sh stop-requested
# D3.5: Renew the runner lease BEFORE the long D4 (g-115-10040). D1 set IDLE and
# heartbeat-tick.sh refuses to tick in IDLE, so nothing renews the lease from D1
# on; a D4 past 3900 s loses it and every fenced agents/<agent>/** write then
# fails no_claim (measured: a stop that produced NO handoff). runner-claim.sh
# heartbeat is NOT heartbeat-tick.sh --bypass-state: not state-gated, and
# token-conditional, so it can never steal a peer's claim. Its OWN call, no
# precondition chained (guard-6424/409). FAIL-OPEN — never abort the stop.
# Rationale (WHY this primitive, the measurement, the residual):
#   core/config/rationale/graceful-stop-lease-renewal.md
Bash: MIND_AGENT=<agent> bash core/scripts/runner-claim.sh heartbeat --agent <agent>
IF rc != 0: Output: "[runner-claim] WARN: stop-time lease renewal failed (rc=<rc>) — D4's agent-dir writes may be fenced no_claim; re-run this exact renewal if so."
# D3.7: A booked run writes its last progress note and releases its hold
# (core/config/conventions/booked-run.md). No booking = no-op. FAIL-OPEN.
Bash: MIND_AGENT=<agent> bash core/scripts/booked-run.sh tick --apply --final --json
# D3.8: Give back this session's board commitments (the world's body-standing-release
# slot, core/config/conventions/domain-hooks.md; g-378-18648). No slot = no-op. FAIL-OPEN.
Bash: MIND_AGENT=<agent> py -3 core/scripts/body-claims-release.py --agent <agent> --sid "$MIND_SID" --standing-only || true
# D4: Consolidation
# A host-served run that compacted during this stop defers it (g-374-17021): this
# call then writes the handoff itself. Load no consolidate, tree or curriculum
# skill after a BOUNDED answer.
Bash: MIND_AGENT=<agent> bash core/scripts/stop-bounded.sh handoff
IF it printed BOUNDED: go to D4.1.
Bash: MIND_AGENT=<agent> bash core/scripts/consolidation-precheck.sh
IF verdict == "FULL": invoke /aspirations-consolidate with: stop_mode = true
ELIF verdict == "FAST":
    Bash: MIND_AGENT=<agent> bash core/scripts/load-consolidation-housekeeping.sh → IF path returned: Read it
    # Follow housekeeping steps with stop_mode = true
ELSE: invoke /aspirations-consolidate with: stop_mode = true
# D4.1 (g-373-141): the D7.0 check, run early. A handoff first written at D7.0's refusal
# misses D6.62's commit and D6.7's flush. On rc 1: write the printed Step 9, re-run this
# line, continue. D7.0 stays the gate. WHY: the .py docstring.
Bash: MIND_AGENT=<agent> bash core/scripts/stop-handoff-check.sh --step D4.1
# D4.5-D6.8: the teardown in one call: session identity, loop_state, the
# runner-session files, the summary, the carrier close, telemetry, the commit,
# the push, then the store flush and the gated lock release. Fail-open step by
# step and exits 0 (rc 2 only while still RUNNING). Each step's WHY: the
# script's comments and the rationale files they name.
Bash: MIND_AGENT=<agent> bash core/scripts/graceful-stop-teardown.sh --agent <agent>
# D7: Apply post-stop mode AND emit the final user-facing message in ONE Bash
# call. The Bash stdout IS the stop-complete message — there is no separate text
# Output block after this. That makes the Bash invocation the unambiguous last
# action of the skill, satisfying return-protocol.md.
#
# CRITICAL — uses {target_mode} CACHED AT GS-0, not a re-read. The file may have
# been deleted mid-stop by a parallel session's recovery-gate manifest-clear (or
# the untraced race observed alpha session-61, 2026-05-07). GS-0 already handled
# the missing-file case with a desync-warning + "assistant" default. D7 trusts
# the cached value; the rm -f below is idempotent (no error on missing file)
# so it cleans up only if the file still exists.
# Single Bash line: shell vars don't persist across separate `Bash:` tool calls.
# Do NOT split this back into "set mode" + "emit message" steps — that reintroduces
# the text-ending-turn problem that return-protocol.md forbids.
# {target_mode} is exactly "assistant" or "reader" — /stop's flag parser
# (stop/SKILL.md Step 0.5) produces only these two values, and GS-0's default
# is "assistant". The binary if/else below is safe by that invariant (else is
# "reader"); session-mode-set.sh is no second check — it also accepts
# "autonomous" — so add a third branch if the target set ever grows.
#
# CRITICAL — the `|| echo "?"` on `_STATE=$(...)` and `_MODE=$(...)` is REQUIRED:
# without it a non-zero session-state-get.sh breaks the && chain and the whole
# farewell message silently disappears (mirrors recovery-gate.sh's probes).
#
# D7.0 (g-373-128): stop-handoff-check.sh leads the chain, BEFORE the mode flip.
# It refuses (rc 1, prints digest Step 9 verbatim) unless THIS stop wrote
# handoff.yaml; only its pass line claims a handoff, never the text below.
# On a refusal: write the handoff and re-run D7 unchanged; D7.05 and D7.1
# follow the re-run that passes.
# Escape hatch (logged): --proceed-without-handoff "<why>". WHY: the .py docstring.
#
# SIGN-OFF (g-373-140): the checkpoint clear rides the flip's &&, so D7 alone
# signs the stop off for a waiting vessel sidecar while any earlier exit keeps
# it for --resume; `|| true` only keeps the verdict printing.
Bash: MIND_AGENT=<agent> bash core/scripts/stop-handoff-check.sh && MIND_AGENT=<agent> bash core/scripts/session-mode-set.sh "{target_mode}" && rm -f agents/<agent>/session/stop-target-mode && { MIND_AGENT=<agent> bash core/scripts/stop-checkpoint.sh clear >/dev/null || true; } && _STATE=$(MIND_AGENT=<agent> bash core/scripts/session-state-get.sh 2>/dev/null || echo "?") && _MODE=$(MIND_AGENT=<agent> bash core/scripts/session-mode-get.sh 2>/dev/null || echo "?") && _RESID=$(ls agents/<agent>/session/running-session-id agents/<agent>/session/aspirations-compact.json agents/<agent>/session/iteration-checkpoint.json agents/<agent>/session/loop-active 2>/dev/null | wc -l | tr -d ' ') && if [ "{target_mode}" = "assistant" ]; then cat <<'EOF'
Agent stopped.
Mode set to assistant (reconciliation-ready). You can mark goals complete, edit tree
nodes, or add guardrails without a mode-switch ceremony. Full access to accumulated
knowledge — ask me anything.
Type `/start <agent-name>` to resume autonomous mode; `/stop <agent-name> --reader` for walk-away safety next time.
EOF
else cat <<'EOF'
Agent stopped.
Mode set to reader (read-only). Chat and query knowledge freely — no writes allowed.
Type `/start --mode assistant` for user-directed edits, or `/start` to resume autonomous.
EOF
fi && echo "" && echo "═══ Stop verified ═══════════════════════════════" && echo "  state=$_STATE  |  mode=$_MODE  |  residual session files=$_RESID" && if [ "$_RESID" -gt 0 ]; then echo "  (residuals from D6 deny — /start's defensive sweep cleans on next session entry)"; fi && echo "═══════════════════════════════════════════════════"
# D7.02 (g-378-18892): the stop tidies up by itself and asks nothing; its block says
# what to write. While its last line is RUN AGAIN, do the lettered items it lists and make
# the call again; it ends the rounds itself (target mode reader: add --final). No block
# (call cut off)? Write in front of D7.05: "NEEDED BY USER BEFORE STOPPING: 1. The stop's
# tidy-up did not finish."
# Rationale (WHY a stop tidies and how): core/config/rationale/stop-closeout.md
Bash, with a 600000 ms timeout: MIND_AGENT=<agent> bash core/scripts/stop-closeout.sh --agent <agent> --path runner || true
# D7.05: stand the deadman net down. The loop's sentinel wake-up outlives the
# stop and fires "re-enter the loop" into the IDLE agent otherwise (coach,
# 2026-09-24 06:38Z: armed 17:45Z, /stop typed 21:23Z, prompt 06:38Z). The gate
# allows the cancel here because D1 set IDLE. Why: rationale/deadman-switch.md.
ScheduleWakeup(stop: true)
# D7.1: Final housekeeping — delete the SID binding, and re-clear the
# stop-checkpoint (idempotent: D7 already cleared it). Runs AFTER D7 so the
# PreToolUse hook can still resolve MIND_AGENT for D7's mode-set call should a
# future edit drop its explicit prefix. This is the terminal Bash of the skill.
# No text output may follow — return-protocol.md.
Bash: SID=$(cat agents/<agent>/session/latest-session-id 2>/dev/null | tr -d '\r\n'); [ -n "$SID" ] && rm -f ".active-agent-$SID"; MIND_AGENT=<agent> bash core/scripts/stop-checkpoint.sh clear >/dev/null || true
```

## Return Protocol

Does NOT return control to the orchestrator. Control flow ends with D7.1 — a
final single-line Bash command that deletes the SID binding file (and re-clears
the stop-checkpoint sentinel D7 already cleared). D7 emits
the user-facing stop-complete message via heredoc; D7.1 is the trailing
binding-cleanup that exists purely as the terminal tool call after D7's
heredoc ends (which is itself a Bash tool call). The harness exits the session
turn after D7.1. On next user message, the agent is IDLE and will follow the
Session Start Protocol (`.claude/skills/start/SKILL.md`).

See `.claude/rules/return-protocol.md` — last action must be a tool call, not
text. The D7.1 `rm -f ".active-agent-$SID"` IS that tool call. No text output
may follow — the D7 heredoc's content IS the user-facing stop message; D7.1
runs silently after (its stdout is just the shell test-and-rm combination,
which produces no user-visible output when the file exists).

## Chaining

- **Called by**: `/aspirations` orchestrator Phase -1.4 (fresh stop, when `stop-requested` exists); `/start`'s hand-off; the stop-pending Bash hook; the Session Start Protocol IDLE branch with `--resume` (FW-11, when a `stop-checkpoint.json` is detected after an autocompact-interrupted stop)
- **Calls**: `stop-bounded.sh` (GS-1 and D4); `aspirations-verify`, `aspirations-state-update` (for in-flight obligation completion); `aspirations-consolidate` OR `load-consolidation-housekeeping.sh` (D4); `stop-checkpoint.sh` (write at GS-0 / clear at D7, re-clear at D7.1); `graceful-stop-teardown.sh` (D4.5 to D6.8, the teardown); `stop-closeout.sh` (D7.02, the tidy-up); many scripts for D1-D7
- **Reads**: iteration-checkpoint.json, stop-checkpoint.json, stop-target-mode, handoff context
- **Writes**: agent-state (IDLE), agent-mode (target), stop-checkpoint.json (write/clear), various session signals
