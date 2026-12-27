# Respond Reference Digest (Step 3c, stale user-gate clear, persona, queue, rare Step 5 rows and the Step 4.5 and 7.5e tails)

Referenced from `.claude/skills/respond/SKILL.md` Steps 3c, 4b, 4.5 and 5 and Sub-step 7.5e. Loaded
on demand — only before `/start` (Step 3c), when an answered question gated a parked goal (Step 4b
Pending Questions), when a persona field or the queue format is needed (Step 5's Persona change row,
Step 4b's close line), when the user replies to a fresh-eyes question or asks for a skill (Step 5's
Fresh-eyes reply and Skill creation request rows), when the answer needed more than Tier 1 (Step
4.5 steps 3-5), or when a tool result contradicted the tree (Sub-step 7.5e steps 2-3), never in the
hot path. Moved word for word from the skill; Step 3c's heading, the stale user-gate clear's trigger
and its go-ahead-only rule, the Persona change row, a pointer row for each moved Step 5 row, Step
4.5's steps 1-2 and Sub-step 7.5e's step 1 stay in the skill.

## Step 3c: UNINITIALIZED State Response

1. Warm welcome: "I'm a continual learning agent. To get started, you'll define The Program (the world's shared purpose) and my Self (my identity as an agent), plus initial aspirations. The Program tells the world WHY it exists. My Self tells me WHO I am. Aspirations are the goals I'll work toward."
2. Show commands:
   - `/start` — Define The Program, my Self, and aspirations, then begin the autonomous learning loop
3. Prompt: "Type `/start` to get going! I'll ask you for The Program, your agent's identity, and aspirations."
4. If user seems confused, suggest example Programs, agent identities, and aspirations or offer a guided walkthrough
5. Answer any questions about the system naturally

## Step 4.5 steps 3-5

Reached only when Step 4.5's tier_used is not "tier-1".

```
3. Identify the topic — one-line description of what the question was about
   (e.g., "how knowledge-tree encoding gate scores combine").

4. Optional: `Bash: bash core/scripts/tree-find-node.sh --text "<topic>" --top 1`.
   Pass its key as --node-key ONLY if the top match has a high score AND covers
   the right subject; otherwise node_key stays null and the consumer decides.

5. File it (one call; skips reader mode and an already-open identical entry,
   writes the diary line, fails open — never block the response on it):

   Bash: tier-escalation-debt.sh --tier {tier_used} --topic "<topic>" \
       --question "<user question>" [--node-key <key>] [--e12 '<json>']

   --e12: Tier-1 retrieve.sh's `meta.empty_with_populated_siblings`, when set
   (scattered coverage, no dedicated node). It promotes the debt to HIGH and
   puts the token and sample keys in the reason text, the single source of truth.
   Priority otherwise: tier-2 MEDIUM, tier-3 HIGH, exhausted HIGH.
```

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

## Fresh-eyes reply (Step 5)

"Row above" means the skill's Step 5 table (its Self update and Priority review rows).

Split the user's reply into Self-portion and portfolio-portion. **Self-portion**: if the user says Self is still right, no self.md change — just record the confirmation. If they give a correction ("Self should be X" / "Update purpose to Y"), treat it as a Self update directive (row above) — edit `agents/<agent>/self.md` with `last_update_trigger: fresh-eyes-review`, then finalize the Phase 2 stub via `bash core/scripts/evolution-complete.sh --revision-id <stub-rev> --reasoning "<≥80-char rationale quoting the user's fresh-eyes correction verbatim>" --signal-source fresh-eyes-review --signal-evidence '[{"type":"fresh_eyes_reply","id":"<pq-id>","outcome":"correction-applied"}]'`, confirm. **Portfolio-portion**: if the user gives any priority guidance ("focus on X", "deprioritize Y", "Z is most important"), route to the Priority review row above (invoke `/priority-review` with the fresh-eyes pq context). Then close the fresh-eyes-* pq, never hand-edit it: `Bash: bash core/scripts/pending-questions-close.sh --agent {pq.agent} --id {pq.id} --answered-by user --rationale "<the full reply text>"`, then `Bash: session-signal-set.sh pq-resolved`. If the reply is ambiguous (only vague praise or critique), surface a follow-up clarifier in this same response before closing it.

## Skill creation request (Step 5)

Route through forge pipeline. Pipe `{"find":"<description>"}` to `skill-gap-record.sh`. If a match fits the user's description, create goal: title `"Forge skill: {gap.procedure_name}"`, `skill: "/forge-skill"`, `args: "skill {gap-id}"`, priority MEDIUM, in best-fit aspiration via `aspirations-add-goal.sh`. If none fits, register one through that script (with `encounter`; procedure_name from user description, estimated_value: `medium`, `type`: `utility` or `analytical` — REQUIRED, g-115-3131: `type` gates the forge developmental bar, so an absent value hands that decision to a default rather than to you; per `core/config/skill-gaps.yaml` gap_types, utility = mechanizes an ALREADY-DERIVED procedure → CALIBRATE, analytical = the OUTPUT needs domain-mature judgment → EXPLOIT, the higher bar; unsure → `utility`, which IS the default, so stating it costs nothing), then create the forge goal targeting it. If user was generic ("make a skill" with no specifics), create goal with `skill: "/forge-skill"`, `args: "list"`. Forge-skill gates (curriculum, threshold, stage) apply at execution time — do NOT pre-check here. Confirm: "I'll queue a skill forge for {description}." In UNINITIALIZED state, acknowledge verbally only.

## Sub-step 7.5e steps 2-3

Reached only when step 1 there noticed a contradiction.

```
2. For each noticed contradiction, name its kind (port_url, schema,
   missing_field, silent_empty or other) and dedup against Step 7.5a-d:
   - If an INSIGHT rb entry was just created on the same topic: drop it
     (7.5a already captured the learning)
   - If Step 6.5 already filed a knowledge_debt entry for the same file
     path: drop it (post-edit reconciliation covers the same node)

3. Score, filter and dual-write the rest in one command. It scores with the
   Phase 4.5 E7 ruler (port/URL 8, schema 7, missing field 6, silent empty 5,
   other 5), drops surprise < 6 (below the noise floor), and appends a
   knowledge_debt entry (HIGH at 7+, else MEDIUM; consumer /encode-session
   Lane 1.6 or autonomous Phase 4.5) and a sensory_buffer encoding_observation
   (replay_priority high_surprise; consumer the consolidation replay queue),
   then the diary line:
   echo '[{"kind":"...","topic":"...","observed":"<X>","tree_said":"<Y>","node_key":"<key or null>","observation":"<one paragraph>"}]' | Bash: bash core/scripts/tool-result-surprise.sh
```

Fail-open: append errors log to execution-diary but never block the response.
