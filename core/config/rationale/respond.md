# Rationale: respond

Referenced from `.claude/skills/respond/SKILL.md`. WHY reasoning for four
structural choices across Step 4b Reader-Mode Observation Surfacing, Step 6.5
Post-Edit Tree Reconciliation, and Step 7.6 Mid-Session Cadence Nudge.
It also holds the skill's step-ownership map and the Step 7.6 tuning note
(see the last section).

## Why reader mode surfaces observations in response text rather than writing (Step 4b)

Reader mode has no write capability — observations the agent notices during
retrieval (a node looks stale, two conventions contradict, a fact in the
tree disagrees with a fact from the workspace codebase) would otherwise
vanish at session end.

Approach A (this implementation): the agent surfaces the observation in
its response text. The user can either ignore it OR mode-switch to
assistant and run `/encode-session` (or a targeted /respond directive)
to capture it. Zero infrastructure — no carve-out from reader's no-write
contract.

## Why Step 6.5 exists separately from Step 6 (Step 6.5 intro)

Step 6 fires on user CORRECTIONS of belief ("X is actually Y"). Step 6.5
fires on user-DIRECTED edits ("fix the bug in script X", "update convention
Y to say Z") — world-changing actions that don't surface as belief
corrections but still invalidate tree knowledge that describes the edited
file. Without this step, the assistant-mode equivalent of autonomous Phase
4.5 is missing: knowledge stays stale until the user happens to ask about
the file and notices the tree is out of date.

Sister mechanism to Step 6's broad re-retrieve (G12/R15), but driven by the
agent's own writes rather than the user's narrative correction.

## Why Step 6.5 follows Step 6 and is not part of Step 5 (Step 6.5 ordering)

**Order vs Step 6**: Step 6 runs FIRST (covers user-correction-driven
reconciliation, which is more specific). Step 6.5 then handles the residual
case where edits happened without belief correction.

**Why not part of Step 5**: Step 5 routes directives into writes; Step 6/6.5
react to writes already-done. Separation keeps Step 5's directive table
clean (one row per directive type) and concentrates encoding-reaction in
6.x.

## Why Step 7.6 uses a cadence nudge rather than forced encoding (Step 7.6)

In assistant mode the autonomous loop isn't running, so the only encoding
trigger that fires automatically is the PostToolUse mechanical hook (T21).
All substantive encoding lanes (Lane 1.x of `/encode-session`) require
explicit user invocation. Long assistant sessions that end abruptly
(window closed, network drop, user moves on) lose every learning that
hasn't been encoded yet — including the `knowledge_debt` entries Steps 4.5
and 6.5 just filed.

This step is a cheap mitigation: count substantive turns, and at a
configured cadence, surface a one-line nudge in the response inviting the
user to run `/encode-session`. No forced writes. No blocking. The user can
ignore the nudge; the counter resets on invocation.

## Why Step 4.5 is not Step 6 (Step 4.5)

**Why this is not Step 6**: Step 6 fires on user CORRECTIONS — the user says
"X is actually Y." Step 4.5 fires on agent-detected GAPS — the tree didn't
have it and the agent had to look elsewhere. Different signal, different
encoding routing.

Moved from the skill on 2026-12-15 (g-306-718): a skill at its size cap makes room for a new step by moving a reason here.

## Ownership Boundaries and Tuning (moved from the skill, Steps 7.5 and 7.6)

Moved word for word from `.claude/skills/respond/SKILL.md` on 2026-12-22: the
Ownership Boundaries subsection that closed Step 7.5 and the Tuning subsection
of Step 7.6. Each overlap rule below is also stated where it applies (Step 6.5
step 1, Step 7.5's FEEDBACK question, Sub-step 7.5e step 2, the 7.5f digest).

### Ownership Boundaries

- **Step 4.5** (respond, this skill) owns tier-escalation encoding debt — Tier-2/Tier-3 retrieval = tree gap signal → `knowledge_debt` entry (E1)
- **Step 6** (respond) owns fact corrections to knowledge tree nodes (user says "X is actually Y")
- **Step 6.5** (respond, this skill) owns post-edit reconciliation — agent-performed Edit/Write may invalidate tree nodes → `knowledge_debt` entry (E2)
- **Phase 6.5** (aspirations-spark, different skill) owns goal-execution-derived guardrails and reasoning bank
- **Step 7.5** (respond) owns user-interaction-derived guardrails, reasoning bank, hypotheses, and experiences
- **Step 7.5e** (respond, this skill) owns tool-result-surprise dual-writes — assistant-mode chat-side analog of Phase 4.5 Probe-Outcome Surprise (E7), filters out anything already covered by 7.5a-d or Step 6.5 (E3)
- **Step 7.5f** (respond, this skill) owns agent-produced review-finding encoding — when the agent itself produces a multi-finding review/audit, each finding routes to rb (+ guardrail if prescriptive) + a per-file knowledge_debt entry (E6); dedup against 7.5a
- No overlap: if Step 6 already handled a user correction for a given node, Step 6.5 does not re-flag the same file; if Step 6 already handled the topic, Step 7.5 does not re-process it; if 7.5a-d created an artifact for a topic, 7.5e does not dual-write the same topic; if 7.5a covered a finding, 7.5f skips it

### Tuning

The cadence value (default 10) is the script's `--cadence` default; pass
`--cadence N` in Step 7.6's step 2 to change it. A future refinement: read from `core/config/aspirations.yaml`
(creating an `assistant_cadence` section if needed) so the value can be
tuned without editing this skill. Not done yet — premature config
plumbing.

## Cross-references

- `core/config/conventions/encoding-triggers.md` E5 row — Reader-Mode Observation Surfacing trigger catalog entry (Step 4b)
- `core/config/conventions/encoding-triggers.md` E2 row — Post-Edit Tree Reconciliation trigger catalog entry (Step 6.5)
- `core/config/conventions/encoding-triggers.md` E4 row — Mid-Session Cadence Nudge trigger catalog entry (Step 7.6)
- G12/R15 — Step 6 broad re-retrieve (sister mechanism to Step 6.5)
- T21 — PostToolUse mechanical hook (only auto-encoding trigger in assistant mode)
- `.claude/skills/respond/SKILL.md` — consumer of this rationale
