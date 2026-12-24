# CREATE_BLOCKER Protocol — Single Source of Truth

Extracted from `.claude/skills/aspirations-execute/SKILL.md`. Loaded on-demand via
`load-create-blocker-protocol.sh`. This is the canonical path for blocker
creation — invoked by Phase 4.0 (fast-path SKIP), Phase 4.1e (unfixable
infrastructure failure), and Phase 0.5b (pre-selection sweep).

The protocol enforces structural correctness (blocker-create-gate.py) and
participant correctness (capability-gate.py) with explicit gate branches.
`create-blocker.sh` runs both gates and every store write in one call
(existing-blocker dedup, blocker-create-gate, conclusion-record, capability-gate,
the Unblock goal, the known_blockers write); this digest says what the model
decides around that call.
Skipping either gate has produced false-positive blockers that put the agent
to sleep on non-problems — the gates are non-negotiable.

Cross-references:
- `.claude/rules/capability-before-user.md` — capability scan rationale
- `.claude/rules/verify-before-assuming.md` — multi-signal + statistical rules
- `.claude/rules/probe-with-canonical-code-path.md` — canonical probe rule
- `core/config/conventions/negative-conclusions.md` — recording protocol
- `rb-226`, `rb-246`, `rb-258`, `rb-245` — reasoning bank lineage

## Protocol

```
CREATE_BLOCKER(failure_skill, failure_reason, goal, aspiration_id, diagnostic_context):

  2.1. RETRIEVAL CHECK (G20 — retrieve-before-deciding.md decision boundary):
     Filing a blocker is a consequential decision. Retrieve prior knowledge
     before committing to it.
     Bash: bash core/scripts/retrieve.sh \
             --category "<failure_reason one-line summary>" --depth shallow
     Scan returned reasoning_bank, guardrails, and tree_nodes for:
       (a) a known workaround for this failure mode, or
       (b) a prior blocker with the same root cause that was resolved.
     IF a viable workaround surfaces: attempt it inline instead of filing.

  2.5. CAPABILITY SCAN (mandatory — see .claude/rules/capability-before-user.md):
     a. Check .claude/skills/ for skill matching failure_skill
     b. Check world/forged-skills.yaml for matching triggers
     c. Bash: world-cat.sh conventions/capability-routing.md
        → check agent-provisionable services list
     d. Decide intended participants:
        - ANY check finds an agent-capable path → agent
        - needs BOTH agent and human → hybrid ([agent, user])
        - ONLY if genuinely human-only → user

  2.55. EVIDENCE for the structural gate (blocker-create-gate.py, Step 2.55), which rejects the four failure modes
     that have repeatedly produced false-positive blockers:
       (1) non-canonical probe — use the skill's companion_script, not a
           synthetic ssh/curl (probe-with-canonical-code-path.md)
       (2) single-signal negation — ≥2 independent evidence entries
           {"tool","command","output","evidence_type"} (verify-before-assuming rule 1)
       (3) statistical negation without a schema probe (rb-245 / rb-258)
       (4) infrastructure blocker without `infra-health.sh check <component>`
     credentials-required also needs a credential-source enumeration (guard-1160).

  CALL create-blocker.sh for Steps 1-4 and 7. It dedups against known_blockers first (same skill,
     unresolved → this goal is appended to that blocker's affected_goals and
     no new goal is made), then runs blocker-create-gate (2.55), records the negative
     conclusion (2.56, fail-quiet, judgment-quality audit), runs capability-gate (2.6),
     files the Unblock goal (title "Unblock: <reason>", priority HIGH,
     participants from the gate; Step 3), writes the blocker entry
     (resolution null; Step 4) and persists known_blockers (Step 7).
     Bash: bash core/scripts/create-blocker.sh \
              --failure-skill <skill> --failure-reason "<reason>" \
              --goal-id <goal.id> --source <world|agent> --aspiration-id <aspiration_id> \
              --blocker-type <infrastructure|resource|user_action|...> \
              --evidence '[...]' --probe-command "<exact command>" \
              [--infra-health-check '{...}'] [--schema-probe-evidence '{...}'] \
              [--credential-source-enumeration '[...]'] [--external-id <id>] \
              --diagnostic-context '{"error_alerts":...,"cascade_chain":...,"attempted_fix":...}' \
              --intended-participants <agent|user|hybrid>

     Branch on the exit code (stdout is always JSON with `flags`):
       0 → `created` or `existing_blocker_appended` (maybe `gate_warning`).
           Do each `next_steps_for_llm` entry (present on `created`): cascade (append same-skill
           pending goals to this blocker's affected_goals: Step 5), notify (6), journal (8).
       1 → STRUCTURAL GATE blocked. Read `gate_output` (the gate's JSON: `reason`,
           `checks[]`), then:
           (a) synthetic probe: re-probe with the skill's canonical
               companion_script and re-run with the new evidence;
           (b) one signal: run an independent second probe (different tool,
               endpoint or evidence_type) and re-run;
           (c) statistical claim: read ONE live record, verify the claimed field
               exists, pass --schema-probe-evidence, re-run;
           (d) infrastructure without a health probe: run `infra-health.sh check
               <component>`, pass --infra-health-check, re-run;
           (e) genuine false positive: re-run with
               --override-blocker-gate "<one-sentence justification>" (append-logged
               to world/blocker-gate-overrides.jsonl).
       2 → CAPABILITY GATE blocked: participants:[user] conflicts with a matched
           agent-provisionable capability. Read `gate_output` (`reason`, `matches[0]`), then:
           (a) the match is right: re-run with --intended-participants agent (or
               hybrid);
           (b) empirical evidence the goal can be self-handled despite the match:
               re-run with --capability-evidence '[{"type":"rb|pipeline|metric|goal|
               guardrail|tree|experience","id":"<id>","claim":"<why it applies>"}]'
               (logs an evidence-approval record). Prefer --evidence over
               --override-agent-match when you have structured support —
               structured > free-text for the user's audit trail;
           (c) genuine false positive: re-run with
               --override-agent-match "<justification naming why the matched skill
               doesn't apply>".
       3 → input error; 4 → Unblock goal creation failed: read `error`, fix, re-run.

     NEVER silently ignore exit 1 or 2. Creating a blocker on insufficient
     evidence puts the agent to sleep on non-problems; filing participants:[user]
     without (a), (b) or (c) is the routing the capability rule forbids.

  6. Notify the user about the blocker.
     (Check world/forged-skills.yaml for a skill whose triggers match
     "notify the user" and invoke it with a blocker-category payload:
       subject: "Blocked: <skill-slug> — <N> goals cascaded"
       message: what's blocked, why, unblocking goal ID, cascade count,
                diagnostic_context summary
     If no matching skill is registered, fall back to a `participants: [agent, user]`
     goal via aspirations-add-goal.sh. Never block blocker creation on
     notification failure — the blocker itself is already persisted.)
  8. Write journal entry about blocker creation + cascade chain
```
