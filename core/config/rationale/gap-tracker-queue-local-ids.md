# Rationale: Gap Tracker Ids Are Queue-Local

Referenced from `.claude/skills/aspirations-spark/SKILL.md` (Phase 6.5 forge awareness, the `deferred-to-goal`
re-check) and `.claude/skills/aspirations-evolve/SKILL.md` Step 9. Explains why the tracker probe is scoped to an
owner's queue and fails closed when the row cannot be attributed.

## Why a bare probe is wrong for a per-agent id

`aspirations-query.sh --goal-field id <tracker>` reads the CALLER's queue. A world-queue id (`g-115-NNNN`) is unique
fleet-wide, so a bare probe is right for it. A per-agent id (`g-001-NN`, the agent-queue aspiration every agent
carries) is allocated per queue (guard-5887, guard-3411, rb-1143): the same string names a different goal in every
agent's queue, and the probe answers with confidence about the caller's own goal. The gap store is fleet-shared, so a
tracker filed in one agent's queue is re-checked by every other agent that meets the gap.

Measured 2026-11-21 (the g-001-05 spark): gap-409's tracker `g-001-171` is a pending LOW Idea (make the replay draw
scripts durable) in the registering agent's queue, and a skipped HIGH Unblock about an unrelated recurring goal in the
probing agent's queue. Read as written, the re-check's "tracker skipped -> deferral VOID" branch would have flipped a
live deferral back to `registered`; an unrelated COMPLETED goal under the same id would have flipped it to the
terminal `satisfied-by-extension`, ending the tracking of work that was still open. The near miss was caught by
re-querying under the owner's `MIND_AGENT`, not by the skill text.

## Why the probe runs as `registered_by`, and why unattributable fails closed

`registered_by` is the best owner signal the gap record carries. It is not proof: a tracker can be filed by an agent
other than the registrar, and a wrong-owner read can return a different goal or nothing (a cross-agent READ fails
silently, guard-6166). So a returned row whose title does not match the work the gap's `resolution_note` names is
treated as unreadable, and a per-agent id with no `registered_by` is unreadable from the start. Unreadable fails
CLOSED (skip), the same rule the re-check already applies to an errored probe: an unreadable tracker is not a dead
one (guard-487), and a wrong void or completion does not self-heal the way one skipped re-check does.

## Why the clause lives in the step that runs

The guardrails already existed and did not stop the skill's own procedure from being wrong: a rule that never reaches
the moment of the action does not act (sig-48, fold the rule into a step that already runs). Both skills restate the
clause in one line, and `test_skill_gaps_hardening.py` drift-checks that both still carry it (guard-426).

## Cross-references

- guard-5887, guard-3411, rb-1143 — goal ids are per queue
- guard-487 — suppression gates fail closed
- guard-6166 — a cross-agent read fails silently
- sig-48 — a rule must reach the moment of the action
- `.claude/skills/aspirations-spark/SKILL.md` Phase 6.5; `.claude/skills/aspirations-evolve/SKILL.md` Step 9
- `core/scripts/tests/test_skill_gaps_hardening.py` — the drift check
