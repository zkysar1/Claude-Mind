---
name: open-questions
description: "Shows the user dashboard: pending questions the agent has logged for the user, goals with participants including user, and blocked goals grouped by blocker reason. Use whenever the user says \"what do you need from me\", \"what's blocked\", \"what questions do you have\", \"what am I on the hook for\", or invokes /open-questions directly. USER-ONLY — Claude must never invoke this autonomously. Primes context first so follow-up is knowledge-informed."
user-invocable: true
disable-model-invocation: true
triggers:
  - "/open-questions"
conventions: [aspirations]
companion_scripts: [core/scripts/open-questions-dashboard.sh]
minimum_mode: reader
revision_id: "skill-bootstrap-open-questions-f2715d"
previous_revision_id: null
---

# /open-questions — User Dashboard

Shows what needs the user's attention: pending questions the agent logged,
goals assigned to the user, and blocked goals grouped by reason. Primes context
first so follow-up discussion is informed by domain knowledge.

**USER-ONLY COMMAND.** Claude MUST NEVER invoke this skill autonomously.
Valid from ANY state (RUNNING, IDLE, UNINITIALIZED).

**Step 0: Load Conventions** — `Bash: load-conventions.sh` with each name from the `conventions:` front matter. Read only the paths returned (files not yet in context). If output is empty, all conventions already loaded — proceed to next step.

## Phase 1: Prime Context

```
1. Invoke /prime
   — Loads Self, guardrails, reasoning bank, category-specific knowledge
   — If UNINITIALIZED and /prime outputs "Nothing to prime": SKIP (continue to Phase 2)
```

## Phase 2: Scan, Classify and Render (script)

```
Bash: open-questions-dashboard.sh build
dash = JSON output (exit 1 = a read failed: name `dash.failures` above the dashboard;
       it still draws from what was read)
```

What the script does, so the dashboard reads the same as before:
- **Pending questions, fleet-wide.** Refreshes every agent's mirror with
  `owncloud-pull.sh --all-agents --only pending-questions.yaml` (best-effort, ~1s;
  `--only` keeps it off the ~59s/agent continuity sweep; a failure is `dash.refresh`,
  never a stop), then reads `pending-questions-read.sh --all-agents --status pending`,
  whose shape-tolerant flatten is the one copy (rb-1786, g-115-3039). Fleet-wide
  because the user asks what the FLEET waits on, not the bound agent (g-115-3074:
  13 → 30 questions visible once both the mirror refresh and the fleet read landed).

## Phase 3: Scan User-Participant Goals (in the script)

- **User goals.** `aspirations-query.sh --goal-field participants user --full`
  (`--full` carries `user_leg_scope`) plus open goals of archived aspirations; closed
  statuses dropped; a goal that carries a pending question is listed once, under
  Pending Questions. Buckets come from `is_decision_like()` in
  `core/scripts/gates/user_leg_scope.py`, the SSOT: A "Decisions Needed" (NEVER compressible), B "Actions Needed"
  (a scope set, or the user is the only participant; 15 highest-priority rows, then IDs), C "Reviewer / Improvement Work" (collapsed BY
  SPEC to IDs; the model never invents its own compression, the 2026-08-04
  g-115-4225 incident).

## Phase 3.5: Blocked Goals (in the script)

- **Blocked goals.** `goal-selector.sh blocked`, drawn as Infrastructure, Dependency
  Chain (heads only), Deferred, Hypothesis Gate and Explicitly Blocked; every other
  reason is counted on one line so the sections add up to the total.

## Phase 4: Output Summary

```
FOR EACH row in dash.decisions:
    Per guard-1066, re-check the row's premise against current state (read the goal,
    the thing it waits on). A stale premise is SURFACED with the finding, under that
    row, so the user can close it. DO NOT COMPRESS, SUMMARIZE, OR OMIT ANY ROW of
    Decisions Needed: every one wants the user's judgment, and hiding one is a
    critical error. Over-surfacing is the safe direction.
Output dash.text, with any stale-premise findings added under their rows.
```

## Chaining

- **Called by**: User only. NEVER by Claude.
- **Calls**: `/prime` (read-only context loading), `open-questions-dashboard.sh
  build` (which runs `owncloud-pull.sh --all-agents --only pending-questions.yaml`,
  `pending-questions-read.sh --all-agents`, `aspirations-query.sh`,
  `aspirations-read.sh --archive` and `goal-selector.sh blocked`)
- **Modifies**: No agent state. The mirror refresh writes peer
  `session/pending-questions.yaml` mirrors from the authoritative store — a
  cache fill, freshness-gated and never clobbering unpushed local writes (the
  manifest baseline gates every overwrite). The dashboard itself is read-only.
