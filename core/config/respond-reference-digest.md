# Respond Reference Digest (Step 3c, stale user-gate clear, persona and queue reference)

Referenced from `.claude/skills/respond/SKILL.md` Steps 3c, 4b and 5. Loaded on demand — only
before `/start` (Step 3c), when an answered question gated a parked goal (Step 4b Pending
Questions), or when a persona field or the queue format is needed (Step 5's Persona change row,
Step 4b's close line), never in the hot path. Moved word for word from the skill; Step 3c's
heading, the stale user-gate clear's trigger and its go-ahead-only rule, and the Persona change
row stay in the skill.

## Step 3c: UNINITIALIZED State Response

1. Warm welcome: "I'm a continual learning agent. To get started, you'll define The Program (the world's shared purpose) and my Self (my identity as an agent), plus initial aspirations. The Program tells the world WHY it exists. My Self tells me WHO I am. Aspirations are the goals I'll work toward."
2. Show commands:
   - `/start` — Define The Program, my Self, and aspirations, then begin the autonomous learning loop
3. Prompt: "Type `/start` to get going! I'll ask you for The Program, your agent's identity, and aspirations."
4. If user seems confused, suggest example Programs, agent identities, and aspirations or offer a guided walkthrough
5. Answer any questions about the system naturally

## Stale user-gate clear (Step 4b Pending Questions)

- **Stale user-gate clear (rb-2516 / g-115-1693).** If the answered pq was a
  user-DECISION question that gated a parked goal -- its `context` or
  `source_goal` names a goal whose `participants` still contains `user` (parked
  per guard-571) -- AND the user's answer AUTHORIZES the agent portion (an
  unambiguous go-ahead, NOT a "no" / "keep it parked" / partial-or-conditional
  answer), drop `user` from that goal so it re-enters the agent selector lane:
  `Bash: aspirations-update-goal.sh --source {goal.source} {goal.id} participants '["agent"]'`
  (also set `handoff_to` if a specific agent should pick it up). This is a
  JUDGMENT step and MUST live here at answer-time, NOT in a mechanical precheck
  sweep: only here is the authorization semantics in context -- a "no/keep
  parked" answer must leave the gate intact, which a participants-contains-user
  + pq-answered sweep could not distinguish (it would wrongly unpark declined
  work). Skip the drop whenever the answer declines, defers, or only partially
  authorizes. Canonical miss: g-309-18 sat pending+unclaimed 3 days after the
  gating pq was answered because the resolution left `participants:[agent,user]`
  intact.

## Persona Configuration Reference

- Persona framework defaults defined in `core/config/profile.yaml` under `persona:`
- Live persona state in `agents/<agent>/profile.yaml` under `persona:` (seeded from config by `/boot`)
- Tone options: `direct`, `friendly`, `formal`, `casual`
- Verbosity options: `terse`, `concise`, `detailed`, `thorough`
- `personality_notes`: free-form string for additional persona guidance (empty by default)
- `use_knowledge_in_chat`: whether to call retrieve.sh for conversational responses
- `surface_pending_questions`: whether to weave pending questions into responses
- `surface_user_goals`: whether to mention user-participant goals
- Persona state: `session-persona-get.sh` returns `true`, `false`, or `unset` (default `true`)
- Only `/start`, `/stop`, and `/boot` may set persona via `session-persona-set.sh`
- User directives like "be more casual" update `agents/<agent>/profile.yaml` persona fields directly

## Pending Questions Queue Format

When the agent needs user input during autonomous operation it files a goal instead of blocking:
`pending-questions-add.sh` creates a user-participant goal keyed `origin_signal pending_question:<id>` and the
agent proceeds with its `default_action`. Never add to `agents/<agent>/session/pending-questions.yaml` (legacy:
existing entries are still read and closed). Status: **pending** (awaiting the user), **resolved** (answered,
via `pending-questions-close.sh`), **retired** (superseded or withdrawn).
