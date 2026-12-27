# Rationale: aspirations-execute phase notes

Referenced from `.claude/skills/aspirations-execute/SKILL.md`. Explanations moved out of
the skill (g-393-45) so the text re-sent after every compaction keeps only what a pass does.
The older reasoning is in `aspirations-execute.md`.

## Why Phase 4 routes cross-agent goals before anything else (Phase 4 Setup)

This setup fires BEFORE the precondition re-check so every subprocess call
in Phase 4 — including pre-claim update-goal and depth-estimate — routes
through the owner's identity. Without it, calls write to THIS agent's queue
and the cross-pulled goal never lands back in the sibling's `aspirations.jsonl`.

## Why preconditions are re-checked after selection (Phase 4 Preamble)

Catches the selector→claim race. The selector already filtered goals with
failing structured preconditions at COLLECT time, but state may have flipped
between selection and now (another agent completed a dependency, a pipeline
produced new output, an upstream process restarted, etc.). Re-evaluate the
goal's structured preconditions cheaply here — before any SSH / API / large
retrieval costs are incurred.

The release passes `--source` because a sourceless release defaults to the world queue and leaves an agent-queue claim held (MAC14).

## Why inbound signals are swept before execution (Phase 3.97)

Between goal selection and execution, inbound signals may have arrived —
board posts from partner agents or partner team-state shifts. Without an
explicit sweep, execution proceeds on stale assumptions.

Per `.claude/rules/retrieve-before-deciding.md` decision point 6 ("acting on
an inbound signal"). Note: the access-email skill handles email-class inbound
signals via its own G6/R10 retrieval (Inbound Signal Retrieval section); this
sweep covers the board + team-state surface that the executor sees.

What the one-call sweep does:

```text
# One fail-open command (never blocks execution; a probe that errors is noted
# under `errors`). It reads coordination posts from the last 30m and keeps those
# another agent wrote (author != MIND_AGENT), and finds partner claims on this
# goal, its blocked_by goals or its aspiration, from BOTH in_flight and
# in_flight_bodies (coordination.md: in_flight alone misses worker claims).
# When any signal fired it runs the retrieval for them (goal.category + the
# first 200 chars of the signals, --depth shallow --read-only) and writes the
# diary line.
```

Phase 4-pre's `execute-open.sh --inbound` runs that same call, with the same
arguments, after its other steps; it is passed only when `ENV_PREFIX` is empty,
since the sweep reads and writes as `MIND_AGENT` and its call never carried the
prefix. Phase 3.97 still makes the decision, at the same point as before, from
the `▸ INBOUND` part. It runs the call itself when that part is missing (a
cross-agent goal, or execute-open printed nothing) or ends "by hand" (the sweep
could not run, exited non-zero or printed no readable JSON). A part that says
"not run/unknown" because the JSON lists errors is read as before: the count
covers only what the sweep could read.

## What the retrieval protocol writes on the side (Phase 4)

```text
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
```

## Why the pre-apply consult is advisory (Phase 4)

```text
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
```

## Why a failed deep goal can be chained (Phase 4-chain)

Inspired by MR-Search (arXiv 2603.11327): chaining N attempts with structured
self-reflection between each episode enables the agent to learn *through*
failure within the same problem context.

## Why both blocker gates are non-negotiable (CREATE_BLOCKER)

Why two gates are non-negotiable: `blocker-create-gate.py` rejects four
structural failure modes — synthetic probe, single-signal negation,
statistical-without-schema-probe, infrastructure-without-health-check.
`capability-gate.py` matches `failure_reason` against agent-provisionable
capabilities to prevent unjustified `participants:[user]` routing.
Skipping either has historically produced false-positive blockers that put
the agent to sleep on non-problems.

## Why Phase 4.1 consults on success too (Phase 4.1)

After goal execution, consult learned guardrails and reasoning bank for
checks relevant to this goal's outcome. This is how the agent applies
lessons from experience — the specific checks are learned behaviors stored
in world/ (guardrails, reasoning bank), not hardcoded here.

For infrastructure goals, this enables learned behaviors to fire even when
the goal appeared to succeed. A "successful" goal can mask real infrastructure
errors that only guardrails know to check for.

Guardrail findings override routine classification: Phase 4-post classified before guardrails ran, so if guardrails found real issues, this IS new information regardless of the skill result.

## Why the experience archive is not skippable (Phase 4.25)

**NOTE (rb-428 compliance gate)**: If you skip this step, `experience-staleness-check.sh`
will set `force_experience_archival` in working memory. The next iteration's precheck
Phase 0-pre2 (`aspirations-precheck/SKILL.md`) reads that sentinel and BLOCKS goal
selection until you compose the record retroactively. Drift is self-correcting within
one iteration — but composing it now, while context is fresh, avoids the retro-compose
tax.

## How utilization feedback is backstopped (Phase 4.26)

BACKSTOP (hot path): `iteration-close.sh`'s `_repair_utilization_pending` runs
inside `do_state_update` immediately BEFORE `phase-4-26-gate.sh`, applying
`--infer --confidence balanced` (falling back to `--all-unknown` on schema<2)
when this phase left `utilization_pending=true`. `do_learning_gate` calls the
same helper again as a no-op backstop for crash-resume paths.

BACKSTOP (direct-skill path only): the `utilization-gate.sh` PreToolUse[Skill]
hook covers `Skill(aspirations-state-update)` invocations that bypass
iteration-close. It does NOT cover the Bash hot path — a PreToolUse[Skill]
matcher structurally cannot (g-115-3123).

MR-Search reflection-quality tracking: helpful items with `source_reflection_id`
write positive downstream signal to `meta/reflection-strategy.yaml →
reflection_quality_log`.

## Why /stop skips reconciliation but not the closes (Phase 4.5)

If `/stop` fired during primary execution, commit/push (Phase 4.2) has already
completed — no uncommitted changes at risk. Reconciliation is defer-safe:
stale nodes get caught by the next session's reconciliation pass or by
`/reflect --curate-memory`. Skip this phase so the iteration reaches
Phase 8-stop faster. `iteration-close.sh --phase verify` and `--phase
state-update` still run afterwards in the orchestrator — they are the
mandatory obligations, they are fast, and Phase -1.4 of the next iteration
then invokes graceful-stop for clean finalization.

After executing a goal, check if the knowledge that informed it needs updating.
This closes the loop: knowledge -> action -> knowledge update.
