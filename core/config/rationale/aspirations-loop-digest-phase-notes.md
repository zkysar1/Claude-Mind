# Rationale: the loop digest phase notes

Referenced from `core/config/aspirations-loop-digest.md`. Holds the WHY, history and measurements that used to sit inline in the digest, moved VERBATIM (comment markers removed) by g-374-707 unit 5 so that every LOOP_CONTINUE re-read of the digest pays for the imperatives only.

The text under each heading keeps its original wording, including statements, measurements and line numbers that were true on the date they name. Inside a section, a line that opens "Note added at move time" is the only text this move wrote. Source for every section: `core/config/aspirations-loop-digest.md` at commit d0944cffa9 (544 lines, 40,296 bytes); the heading names the block, and the digest keeps the imperative beside a pointer to this file.

## Header — the reload-cost claim (stale)

of the iteration body is condensed here so LOOP_CONTINUE re-reads pay
~2k tokens instead of ~15k. For rare edge cases (full pseudocode, historical
notes, fallback branches) read the SKILL.md directly.

Note added at move time: the "~2k tokens instead of ~15k" figure was already false when this move was made. The digest read 544 lines / 40,296 bytes (40,037 characters) at commit d0944cffa9, about five times the 8k bytes that 2k tokens could hold even at 4 bytes per token, and 4 bytes per token is the generous end for id-dense text (.claude/rules/self.md records a measured low of 2.228 bytes per token on id-dense markdown). g-374-707 unit 4 carried the same figure verbatim into core/config/rationale/aspirations-orchestrator-phase-notes.md with its own correction note; this move drops the number instead of replacing it with another that would go stale.

## Phase 1.5 — the strategic-scan safety net and why the diary markers are not evidence

SAFETY NET (g-115-4691): the TIME trigger is now ALSO gated in bash by
strategic-scan-cadence-check.sh, registered in _cadence_registry and run
by the precheck Phase 0.5e cadence battery. Idempotent with this phase via
the shared stamp (same pairing as evolution Phase 8.8 <-> precheck 0.5j).
This phase still owns goal_cadence + recurring_settling, which fire SOONER.
The two diary markers above are NOT evidence this phase ran: they sit
INSIDE the LLM-skippable THEN block, so they inherit its skippability —
measured 0 markers in 178 diary lines on a box whose stamp was 3.9h fresh.

Note added by item 362 (2026-12-20): the phase no longer decides goal_cadence and recurring_settling by hand. `strategic-scan-cadence-check.sh --all-triggers` counts this agent's closes since the stamp from the execution diary (the learning-gate phase_end markers, which a recurring close writes too, since recurring-close.sh runs that iteration-close.sh phase) and the share of them that went through recurring-close; the script's module docstring says how. A unit a worker Body closed is not in that count: a Body skips the learning gate, so its close leaves no marker. Exit 2 means the diary or the stamp could not be read, and exit 1 with no `scan_due=false` on stdout is a crash, never "not due". The phase then runs no scan: a scan decided on a guess is what the check removes, and the precheck battery's time gate above still bounds how long the scan can wait.

## Phase 2 — the all-blocked quiescence branches

all-blocked sub-skill owns the B-ladder. Quiescence gate
(B6.5) branches three ways: rc=1 denied → B6.7 targeted deep
work; rc=0 approved + approved_but_drainable=true → B6.8 drain
ONE hygiene unit (decompose/hypothesis/finding) then B7.2
sleep; rc=0 approved + drainable=false → straight to B7.2
quiescent sleep (back-compat preserved). (g-303-28)

Note added at move time: the same three-way branch is written in `.claude/skills/aspirations-all-blocked/SKILL.md` Step B6.5 (rc=1 denied to B6.7; approved with drainable debt to B6.8 then B7.2; approved without to B7.2).

## Phase 4 — why the claim-conflict gate reads both shapes

BOTH, or this HARD gate is permanently open (g-306-276). `in_flight`
is REDUCER-OWNED — team-state-in-flight.sh SKIPs the stamp for any
non-reducer Body and writes `in_flight_bodies.<sid>` instead — so a
partner running as a WORKER Body is invisible in `in_flight`, which
is EVERY live claim on a multi-body fleet. Measured 2026-08-10:
in_flight null for all 4 live agents while 3 held body-row claims.
`--field` returns the whole nested map; no new endpoint needed.
Staleness is body_row_reaper's job (180min carrier grace), not this
gate's — do not add a second freshness policy over one store.

## Phase 4 — the same-surface coordination probe

Same-surface coordination probe (g-305-03): the in_flight gate above
catches a partner CURRENTLY claiming this goal; it does NOT catch a
partner who already SHIPPED overlapping work and released (canonical
2026-05-13 race — zeta shipped g-115-697, alpha claimed same-surface
g-115-696 4h later). Before claiming, run the advisory check
(git log --since=2h over the goal's surface + partner last_active +
coordination-board partner claim/completion posts naming this goal-id
— the board is the one surface that survives cross-box store
partitions; g-001-311, guard-997, rb-3296):

## Phase 4 — why a cross-agent goal must declare its owner

CROSS-AGENT GOALS MUST DECLARE THEIR OWNER (g-115-5570). When the
selector's source is 'cross-agent:<owner>' (routed_to_me true),
append `--cross-agent-owner <owner>` to the call above. Agent-queue
ids are per-agent, so the probe now treats a bare `--source agent`
id as a PRIVATE record and skips the board lane entirely — correct
for your own g-001-0N cadence goals, WRONG for a cross-agent goal,
which names one shared record a partner genuinely can contend.
Omitting the flag on a cross-agent goal silently disables the only
real race this lane still catches.

Note added by LLM-reduction item 392: `goal-claim-start.sh pre` now takes the source as written and does this split itself (`cross-agent:<owner>` becomes `--source agent --cross-agent-owner <owner>` for the probe, the raw form for the partner in_flight check), so the digest passes `{source}` unchanged; an explicit `--cross-agent-owner` that disagrees exits 2. An unreadable partner check used to hold nothing back: `pre` reported it and the probe verdict stood.

Since 2026-12-23 (owner's word) an unreadable partner check stops the claim: `pre` answers `partner_unread`, with the reason in `partner_check_error` and an UNREAD line on stderr, and the digest aborts as it does on `partner_held`. A reply with no JSON is treated the same way. WHY: the claim endpoint refuses a partner's goal only while the claim is younger than `claim_timeout_hours` (4). Past that, or with no claim on record, it hands the goal over without a liveness check, so this gate is the only thing protecting a partner who is still working. The cost: `agent_status` is one read for every goal, so while it stays unreadable no goal is claimed, and the next iteration's check is the retry. Selection (`partner-held-goals.sh filter`) still keeps every goal on a broken read: it is a hint, and this gate decides.

## the IF source==world guard (Phase 4) — why it is gone

THE `IF source==world` GUARD IS GONE (g-306-249). Claim on BOTH
sources. The guard existed because the daemon claim endpoint
REFUSED agent-queue goals with `400 agent_queue_goal`, and the
parse rule below reads any `error` field as "journal abort +
LOOP_CONTINUE" — so dropping it prematurely would have aborted
every agent-source iteration, silently halting the entire
recurring cadence (g-001-01..g-001-10 all live in the agent
queue). That premise is now false on both halves, and both were
MEASURED before this line changed, not inferred:
  - endpoint: g-306-238 landed `&source=agent`. LIVE-probed on
    2026-08-07 with two zero-mutation calls —
    `id=<absent>&source=agent` answers "not found in AGENT
    queue" (a world-resolving daemon says "world queue"), and
    `source=bogus` answers 400 `invalid_source`, a branch that
    exists only in the post-g-306-238 module. Probing the LIVE
    endpoint rather than the file on disk is the whole point:
    pytest imports fresh, the daemon does not (guard-984/742).
  - wrapper: `aspirations-release.sh` hardcoded `source=world`
    and swallowed `--source` into an unread PASSTHROUGH array.
    Fixed FIRST, backward-compatible by default, so Phase 5.3
    below can pair a release with this claim. A claim protocol
    with no matching release strands a claim on every recurring
    cadence goal.
A prior goal recommended dropping this guard on the premise that
"the script already supports both sources" — true of the arg
parser, false of the endpoint. Read that as the standing
caution: BOTH layers have to be measured, and neither vouches
for the other (guard-2374 in both directions).

Note added at move time: the verify-learning check at core/config/verify-learning-checks.jsonl line 8723 still greps for the OLD guarded line form (`IF source==world:` followed by the claim call) and reads FAIL at this commit, before and after this move. That check is stale since g-306-249 and is not changed here.

## Phase 4 — why --source is not optional on the claim

`--source` IS NOT OPTIONAL NOW. The wrapper OMITS the query param
when the flag is absent, so the endpoint's "world" default
applies — an agent-queue goal claimed without it resolves the
WORLD queue, is not found there, and 404s. Dropping the guard
above without adding the flag here would have converted a
deliberate skip into a hard failure on every cadence goal.

## fallback record read (Phase 4) — the original justification

The paragraph that follows is the ORIGINAL justification, kept
because it names what goes wrong when the record is absent and
that hazard is unchanged — only the delivery path moved.
The claim used to be the ONLY full-record delivery in the loop
while the guard above gated it off for agent-queue goals, so
they reached Phase 4 with NO `verification` and NO
`description` anywhere in context. Both
upstream surfaces omit them BY DESIGN: the compact is a 27-key
projection, and the selector candidate carries 17 keys whose `raw`
sub-object is the SCORE BREAKDOWN, not the goal record (an easy
thing to assume otherwise). Measured 2026-08-01: 42 of 92
non-terminal agent-queue goals fleet-wide are NON-recurring and 29
of those carry verification — live on all 5 agents, and mostly
Unblock/Idea/Resolve goals with no `skill` field to drive
execution either. Recurring cadence goals are unaffected in
practice (their verification restates the title and `skill` IS
delivered), which is why this stayed invisible.

## Phase 4 — why phase-start is written after the claim

phase-start AFTER the claim (g-115-1371 / rb-1533): the phase-4-execute marker
MUST post-date claimed_at so the Phase -0.5c.1 stranded-claim sweep's "diary
entry after claimed_at" in-flight signal survives a long post-claim pause
(backgrounded tests, stop-hook re-entry). The prior order (marker BEFORE the
claim) false-released legitimately-in-flight goals. phase-start also means
"Phase 4 began": an autocompact orphan that never reached this line lacks the
marker and is correctly released; a paused-but-working goal has it and is kept.
(A pre-claim diary window or in_flight match would NOT discriminate — both
signals predate the autocompact and persist into the orphan, permanently
freezing the canonical empty-diary orphan.)

## Phase 4 — why the in-flight stamp is kept although the claim stamps it

NO LONGER SOURCE-ASYMMETRIC (g-115-3199, corrected by g-306-249).
`_post_claim_effects` stamps in_flight + current_focus on every
rc=0 claim, and the claim now runs on BOTH sources — so this call
is redundant on both, not just on world. It is KEPT anyway, and
deliberately: the stamp is idempotent, and it is the only stamp
path left on any branch where the claim did not return rc=0 but
execution continues. Do not delete it on the strength of the
claim-side wiring alone — that reasoning was already wrong once
here in the opposite direction.

## Phase 4.1 — the recurring and non-recurring signal-mutation paths

RECURRING path (Magic Wand #1, alpha session-60): recurring-close.sh
invokes recurring-loop-state-mutate.sh BEFORE the four iteration-close
phases; it applies Block A/B/C/D atomically under the WM lock and
returns the post-flip outcome on stdout (so the Block A/C routine→deep
flip reaches verify/spark). Running Phase 4.1 in parallel here would
double-count streaks + corrupt cargo-cult detection.
NON-RECURRING path (g-115-1785): iteration-close.sh state-update passes
--recurring false to loop-state-bump-counters.py, which applies Block
A/B + the Block C ceiling-RESET + Block D _this_session counters under
the same RMW as the goals_completed bump. The Block A/C outcome FLIP is
OMITTED (non-recurring goals default to deep — no routine→deep flip to
make — and a state-update-time flip can't reach the already-run
verify/spark; see core/config/rationale/signal-mutation.md). A deep
non-recurring close therefore RESETS routine_streak_global (the drift
this fix eliminated) via bash, not via a fragile LLM patch.

Note added at move time: the same two paths are described in the digest section "Signal mutation is FULLY bash-owned on BOTH paths", which stays; this block repeated it with the Block A/C flip detail.

## Phase 5.3 — why the release is source-agnostic

SOURCE-AGNOSTIC since g-306-249 — this is the RELEASE half that
HAS to move with the Phase 4 claim guard above. A claim protocol
with no matching release strands a claim on every recurring
cadence goal, and nothing else clears it: neither
recurring-close.sh nor iteration-close.sh touches `claimed_by`
(positive-controlled: 82/296 "goal" matches in those files, 0
for claimed_by). Both wrappers accept `--source` and both daemon
handlers resolve paths from it (`complete_by` L3375/L3392,
`release` L3644/L3650) and pop `claimed_by`.

## Phase 5.3 — the stranded-claim sweep is a net, not the owner

NET, not owner: stranded-claim-sweep.py releases anything missed
and is already source-aware (it forwards `source` through
rt_call and never went through the wrapper). Do not read its
existence as license to skip the release here — a swept release
is minutes-to-hours late and posts no board pairing.

## LOOP_CONTINUE — why the orchestrator makes no loop_state write

g-283-04/05/06 + g-115-1561: the orchestrator's LOOP_CONTINUE makes NO
loop_state write. Bash gates own the counters + accumulators:
recurring-loop-state-mutate.py (routine_streaks, signals, *_this_session via
recurring-close), loop-state-bump-counters.py (goals_completed,
productive_goals, AND evolutions / last_evolution_at / alignment_check_at /
touched — g-115-1561 — via iteration-close + aspirations-select/-evolve).
The only residual LLM loop_state writes are slot-specific read-merge-writes
in the learning-gate (circuit-breaker pair) and all-blocked (idle/backoff)
sub-skills — see "LLM-owned fields" above. Pinned by
test_compact_restore_loop_state_shape.py (g-283-03),
test_loop_state_counter_advance.py (g-283-06 + g-115-1561).

## Cross-references

- `core/config/rationale/signal-mutation.md` — the Block A/B/C/D signal-mutation reasoning that the Phase 4.1 pointer and the section "Signal mutation is FULLY bash-owned on BOTH paths" rely on
- `core/config/rationale/aspirations-select-phase-notes.md` — the same move for the select skill (g-374-707 unit 2)
- `.claude/skills/aspirations-all-blocked/SKILL.md` Step B6.5 — the owner of the quiescence branches summarised in the Phase 2 section above
- `core/scripts/tests/test_stranded_claim_sweep.py` — pins the phase-start-after-claim ordering of the Phase 4 block
- `.claude/rules/rationale-extraction.md` — why this file exists
