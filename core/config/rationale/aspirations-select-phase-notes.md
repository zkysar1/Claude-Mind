# Rationale: aspirations-select Phase Notes (the WHY that moved out of the skill)

Referenced from `.claude/skills/aspirations-select/SKILL.md`. This skill is loaded again by every
resident after every compaction (g-374-707), so each section below is the history, measurement or
incident text that used to sit inline as a comment next to an imperative; the skill keeps the
imperative in condensed form and points here. Text moved verbatim (comment markers removed), so a
reader who is surprised by a phase can still read exactly what its author wrote. The bracketed
lead-in names the phase it came from.

## Why the partner-claim filter reads BOTH shapes of in_flight [Algorithmic Scoring]

Partner-claim filter: drop any goal the partner is already in_flight on.
This is the live claim-conflict HINT — it avoids wasting decomposition and
context-fetch effort on a goal we would lose at the Phase 4 claim-conflict
gate anyway. The authoritative gate still runs in the orchestrator (digest
Phase 4) immediately before aspirations-claim.sh, because partner state can
flip between this filter and the claim attempt.

BOTH SHAPES ARE REQUIRED, AND READING ONLY `in_flight` OPENS THIS FILTER
COMPLETELY (g-306-276). `in_flight` is REDUCER-OWNED: team-state-in-flight.sh
stamps it only when this box's running-session-id exists AND equals MIND_SID,
and SKIPs for every other Body — writing `in_flight_bodies.<sid>` instead.
So a partner running as a WORKER Body is invisible in `in_flight` (measured
2026-08-10, alpha: null for ALL four live agents while three held live
body-row claims). Same defect g-306-160 repaired in
goal-pickup-coordination-check.py ("silently opened"); this is the second of
three readers, the digest Phase 4 hard gate the third.

Staleness is the REAPER's job, not this filter's: body_row_reaper (via
stranded-claim-sweep) deletes rows whose carrier is stale for
DEFAULT_REAP_STALE_MINUTES (180). Do NOT add a second freshness heuristic
here — it would drift and put two policies on one store. The ~3h bound
holds ONLY because every row is born with a carrier (g-306-349); a
carrier-less row is unreapable at ANY age.

WORLD AND SAME-OWNER CANDIDATES ONLY (g-115-8567). Agent-queue goal ids are
allocated per queue, so every agent has a g-001-NN of its own: on 2026-12-05
the five asp-001 queues had used 449 distinct ids, 375 of them in two or more
queues (live rows plus evicted census). A partner's row names an id and no
queue, so it can name the same record as a candidate only when that candidate
is a world goal, or a goal in that partner's own queue routed to you (source
cross-agent:<partner>). Your own agent-queue candidates (source=agent) live in
your queue, and another owner's cross-agent candidate lives in a third queue:
a bare-id match there drops work the partner does not hold. Measured
2026-11-25 (g-115-11681): zeta in flight on its g-001-05 while alpha's ranked
pool carried alpha's own g-001-05. rb-12664 (echo, 2026-10-01) measured the
same on g-001-01 and kept the match for cross-agent candidates; keeping it for
the owner only keeps that backstop without matching a third agent's
same-numbered goal.

## Why the directive-honor rule is a HARD rule [Phase 2.07]

The selector's directive_boost (+3.0, criterion 13b) already ranks a directed goal near
the top, but that boost is a SILENT scoring nudge — the LLM selection path (lane
discipline / self-abstention / focus judgment in Phase 2.5–2.55) can still pass over it.
On 2026-07-20 a USER DIRECTIVE targeting zeta (g-315-390, +2.0) was lane-skipped as
"Echo's ARC lane" across 5+ selections over 8h; directive_boost pushed it to #1/#2 every
time and the LLM skipped it anyway (0 acks, 0 read-receipts) — then re-committed the
identical skip live DURING the g-115-2797 investigation. THEREFORE:

## Why the stale-trigger guard exists [Phase 2.07 insight scan]

Stale-trigger guard (g-115-2969 / rb-4860): a trigger whose affects:<goal-id>
target has ALREADY gone terminal is moot — acting on it decides about
finished work AND can clobber the completer's outcome_note (incident
g-335-94: a stale zeta trigger for g-335-94, which completed ~1 min after
the post, drove a moot select decision + overwrote bravo's outcome_note).
`insight-trigger-scan.sh` reads each affected goal's status and acks the
trigger as stale when all of them are completed, skipped or expired.

## Why a finding is a note on the goal it affects, not a goal of its own [Phase 2.07 insight scan]

Until 2026-12-26 an `invalidates` finding was answered with an `Investigate:`
goal about the affected goal. That left two open goals where there had been one,
and the affected goal's executor saw neither the finding nor the other goal. The
finding now goes on the affected goal's `progress_note`, which the claim tells its
executor to read first; the person about to do the work is the one who can tell
whether its premise is gone, and a goal without a premise closes on the spot.

## Why a failed string precondition advances lastAchievedAt [Precondition Gate]

SHAPE-RECURRING TRAP — string-precondition twin (g-241-04 / rb-441).
When a recurring goal's string precondition fails AFTER the time
gate elapsed, advancing lastAchievedAt prevents overdue_ratio
runaway. Without this branch, a string precondition that
consistently returns "not met" leaves the goal pinned at
increasing urgency every cycle, mirroring the structured-
precondition trap that recurring-precondition-sweep.py
already handles. The structural fix lives in the sweep
script; this branch handles the LLM-evaluated path that
the sweep cannot reach.

MUST NOT increment consecutive_routine — the goal was never
closed, only shelved by the precondition filter. Cargo-cult-
detector reads consecutive_routine as the "this goal keeps
getting closed cheaply" signal; bumping it on a not-run
would corrupt the calibration logic.

The time-gate check matches recurring-precondition-sweep.py's
_iter_recurring_past_gate predicate: lastAchievedAt is not
null AND elapsed_hours >= interval_hours. Goals that are
recurring but have never run (no lastAchievedAt) skip the
advance — they have no urgency-runaway problem yet.

Since 2026-12-18 the branch calls `recurring-precondition-sweep.py
--shelve <goal-id> --source <world|agent>` instead of writing
lastAchievedAt itself. The hand-write left out the shelve trace
(last_shelved_at, last_shelve_reason) that g-005-28 added to the
sweep, so a goal shelved here read as a genuine close to every
reader of the `lastAchievedAt == last_shelved_at` discriminator
(recurring-starvation-check.py, predicate.py). The script applies
the same time gate (interval_hours, else remind_days * 24, else
24) and writes the trace first, then lastAchievedAt. Whether the
string precondition is met stays the model's judgment.

## Why the Phase 2.27 retrieval passes --goal [Phase 2.27]

--goal is REQUIRED here and is NOT optional decoration (g-115-3466).
retrieve.sh records the consult into agents/<agent>/session/retrieval-session.json
only when it can name a goal. Absent --goal it falls back to
retrieve.py::_infer_in_flight_goal_id(), which reads team-state in_flight — and
THIS phase runs during SELECTION, strictly BEFORE the Phase 4 claim that sets
in_flight. So the infer can only ever resolve to null (no write at all) or to the
PREVIOUS goal (a write credited to the wrong goal). Either way the consult that
did happen is invisible for the goal it was performed for, and
pre-apply-consult-drift-gate.py — which keys on `retrieval-summary: performed=false`
for framework-deep closes — advances its streak on a COMPLIANT close. An
enforcement layer that cannot see the compliance it demands punishes the compliant
and trains the agent to distrust the sentinel, which is the same drift-to-miss the
gate exists to stop.
MEASURED 2026-07-27 (mtime discriminator, alpha): in_flight populated + no
--goal DOES write (so the infer leg itself is sound — the defect is this call
site's ordering, not the fallback); in_flight null + no --goal does NOT write;
--read-only suppresses the write in all cases. The sibling call site in
code-review-protocol.md step 4 needs NO change: it runs inside Phase 4, after the
claim, where infer resolves correctly.
Caveat: on a sanctioned deviation the executed goal may differ from
ranked_goals[0], so this pre-write can name a candidate that is not ultimately
claimed. That is strictly better than naming the previous goal or nothing, and the
Phase 4 goal-execution retrieval (which passes --goal explicitly) corrects it.

## Why abstention has two exemptions [Phase 2.55]

Can I add genuine value to this goal given my capabilities?
Not about effort — about capability match. (arXiv 2603.28990: 8.6% voluntary
abstention in top model improves overall system quality.)
DIRECTIVE EXEMPTION (guard-1310, g-115-2797): a goal in directive_targeted_goals
(Phase 2.07 — directed at THIS agent) is NOT abstainable on lane/focus grounds. Only a
GENUINE capability gap justifies deferral, and it must be a justified-deferral ack
(--reply-to the directive naming the hard blocker), NEVER a silent abstain. "Focus
mismatch" / "not my lane" is satisfied by the directive itself — do not abstain on it.
CROSS-AGENT-ROUTED EXEMPTION (g-115-2940): a candidate with routed_to_me==true
(source='cross-agent:<owner>') is BY CONSTRUCTION routed to THIS agent —
collect_cross_agent_candidates' strict-match contract only pulls goals where
intended_agent==agent_name. So it IS your work, not "someone else's goal": a
'cross-agent'/not-my-lane/'focus mismatch' abstention on it is ALWAYS wrong (the
exact bug this goal fixes — bravo abstained 13x from its own HIGH-routed g-001-339,
reading source='cross-agent:alpha' as "alpha's goal"). Do NOT set abstained_by or
deviation=cross-agent on a routed_to_me candidate. Only a GENUINE capability gap
(the goal needs a skill outside your "What I Do") justifies deferral — and then via
defer_reason naming the hard gap, never a lane abstention. The intended_agent
stamp IS the tasking.

## Why Phase 2.95 stays, and what it owns [Phase 2.95]

Write an iteration checkpoint with the selected goal id. Survives autocompact
so `postcompact-restore.py` can tell the model exactly which goal was picked —
prevents post-compact goal-substitution drift (bug traced 2026-04-22 alpha
session-56: pre-compact selected g-115-22, post-compact resumed as /decompose
g-250-13 because the compact summary reconstructed the wrong in-flight goal).

Cleared in `/aspirations-execute` Phase 8 on goal completion and in
`/start --recover` / `aspirations-graceful-stop` D6.

**This phase is NO LONGER the only anchor for EITHER source (g-115-3590; the
`source == agent` half was still true when that was written and stopped being
true at g-306-249 — see the DECIDED block below, which is the current answer).**
`aspirations-claim.sh`
`_post_claim_effects` now anchors the checkpoint itself on every rc=0 claim, so
a loop that selects by calling `goal-selector.sh` directly instead of invoking
this skill still gets a world-goal anchor — that drift was the measured cause of
101 `update_against_missing_checkpoint` rows on one box. The claim chokepoint
uses ENSURE semantics (writes only when no checkpoint exists or it names a
DIFFERENT goal), so when this phase has already run its RICHER anchor
(`selector_score`, `skill`, `cross_agent_owner`) survives untouched.

**DECIDED, do not re-derive (g-306-249): this phase STAYS, and the claim
chokepoint is the NET — they do not half-own the invariant.** The reason above
has changed and the conclusion has not, which is exactly the case worth writing
down. Agent-queue goals used to be unable to reach the chokepoint at all: the
daemon refused them `400 agent_queue_goal` "by design" and the loop digest
guarded the claim with `IF source==world`. Both are now false — g-306-238 landed
`&source=agent` (LIVE-probed 2026-08-07: `id=<absent>&source=agent`
answers "not found in AGENT queue", `source=bogus` answers 400 `invalid_source`)
and g-306-249 dropped the digest guard. So the chokepoint DOES anchor agent-queue
goals now, and this phase is no longer the only init site for `source == agent`.

It stays because it is the SOLE WRITER of two fields the chokepoint cannot know:
`cross_agent_owner` and `selector_score`/`skill`. `cross_agent_owner` is derived
HERE, from `goal.source.startswith('cross-agent:')`, and the source is translated
to plain `'agent'` before any claim runs — so by the time `_post_claim_effects`
sees it, the owner is unrecoverable. Phase 4's claim block READS that field back
to env-prefix the owner's writes. A cross-agent goal whose anchor lost
`cross_agent_owner` writes its state into the WRONG agent's tree, silently.

The split is therefore: **this phase owns the anchor's CONTENT; the chokepoint
owns its EXISTENCE** (ENSURE semantics — writes only when absent or naming a
different goal, so this phase's richer anchor survives). Retiring this phase
requires moving `cross_agent_owner` into the claim first, not merely observing
that the claim now anchors.

## Self-Alignment counter: why bash owns it [Self-Alignment Check]

goals_since_last_alignment_check is RESTORED from loop_state.alignment_check_at
(orchestrator Phase -0.5) and INCREMENTED bash-side by iteration-close.sh
(loop-state-bump-counters.py --goal-id, fires every goal close, both outcomes).
Do NOT mutate it in-context here -- bash owns it (g-283 single-writer). Before
g-115-1561 the in-context `+= 1` / `= 0` were discarded at LOOP_CONTINUE, so it
stayed frozen at 0 and only all_recurring / recurring_heavy ever triggered.
The command above computed the trigger: all_recurring (every ranked goal
recurring), recurring_heavy (>= 5 goals and > 90% recurring), or the counter
>= planning.check_interval_goals.

Reset the bash-owned cadence counter (persists across iterations, unlike the
retired in-context `= 0`). loop-state-bump-counters.py is the single writer.

Since item 443 the reset is no longer a call of its own: `work-alignment.sh check
--reset-alignment` runs `loop-state-bump-counters.py --reset-alignment` first, as
the separate call did, and reports it as `reset_alignment`. That writer is
fail-open (exit 0 on every failure, a WARN on stderr), so `applied` is true only
when it printed its own `reset-alignment applied` line; a failed reset never
stops the check or the selection, as before.

## Cross-references

- `core/config/rationale/directive-honor-read-window.md` — why the ACK read is 24h and the HONOR read 96h (Phase 2.07)
- `core/config/rationale/directive-honor-addressee-set.md` — who a directive binds (Phase 2.07)
- `core/config/rationale/read-handoff-fields-at-selection.md` — why Phase 2.9 reads the handoff fields at selection
- `core/config/rationale/locus-gated-abstention.md` — why Phase 2.55's double-abstention defer is conditional
- `core/config/rationale/selector-index-0-is-a-hoist.md` — `ranked_goals[0]` is a hoist, not the argmax (Phase 2.94)
- guard-1310 — the directive-honor hard rule; g-115-2797 — the investigation behind it
- g-306-276 (both in_flight shapes), g-115-3466 (--goal on the Phase 2.27 consult), g-115-2940 (cross-agent-routed exemption), g-306-249 (Phase 2.95 stays)
- `.claude/skills/aspirations-select/SKILL.md` — the consumer of this rationale
