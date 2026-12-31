<!-- Body of /aspirations-execute's Phase 4.0 Structured SKIP Fast-Path and its CREATE_BLOCKER Protocol. Moved verbatim from .claude/skills/aspirations-execute/SKILL.md (LLM reduction, research item 585, 2026-12-27) so the common path stops loading it. Read only when the goal's skill returned INFRASTRUCTURE_UNAVAILABLE or RESOURCE_BLOCKED at preflight. -->

## Phase 4.0 body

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
         --goal-id <id> --source <world|agent> --aspiration-id <asp-id> \
         --evidence '[...]' --probe-command "<exact>" \
         [--infra-health-check '{...}'] \
         [--schema-probe-evidence '{...}'] \
         --diagnostic-context '{...}' \
         --intended-participants agent
Read JSON: act on flags; perform each entry in next_steps_for_llm.
```

Both gates are non-negotiable: never skip `blocker-create-gate.py` or `capability-gate.py`.

Cross-references: `.claude/rules/capability-before-user.md`,
`.claude/rules/verify-before-assuming.md`,
`.claude/rules/probe-with-canonical-code-path.md`, `rb-226/246/258/245`.
