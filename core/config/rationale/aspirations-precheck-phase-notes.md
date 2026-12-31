# Rationale: Aspirations Precheck Phase Notes

Referenced from `.claude/skills/aspirations-precheck/SKILL.md`. The WHY, incident and measurement text of
some precheck phases, moved out of that file so every load of the skill carries what a pass must DO
(g-374-707 unit 6). Read this when changing a phase or when a step surprises you, not on a normal pass.
Each section holds the lines as they stood in the skill (revision dcfa8896f6), in file order, with the
comment markers of a comment run removed, so a line here may run on from a line that stayed in the skill.
The imperative of each block stays in the skill, beside a one-line pointer to its section here.

## 0-pre.0d REGISTERED

Skill: ## Phase 0-pre.0d: Sentinel Battery (g-115-2303 — ONE call replaces th, lines 281-289 at 4d80e56841.

```text
The force-gate/pending sentinel gates below (Phases 0-pre..0-pre6) are
enumerated by ONE script call. The script owns the slot list
(`core/scripts/_sentinel_registry.py` — shared with `stale-sentinel-canary.py`,
single source of truth), so a REGISTERED phase can never silently fall out of the
protocol: post-autocompact, "run the battery" is the only line that must survive
summarization; the output re-derives the full battery. (Origin g-115-2302: a
reconstructed protocol carried 3 of 6 phases and a set sentinel sat unread for
3 iterations.) Adding a new sentinel gate = one registry entry + its consumer
phase section below.
```

Skill: ## Phase 0-pre.0d: Sentinel Battery (g-115-2303 — ONE call replaces th, lines 401-414 at dcfa8896f6.

```text
REGISTERED is load-bearing, and the word was added the hard way (g-115-3678).
This paragraph used to promise that a phase "can never" fall out — an unqualified
guarantee the battery cannot give, because its N is its OWN registry, not the set
of consumer phases below. Phase 0-pre2.5 shipped a consumer with no registry
entry, so the battery truthfully reported "all 6 registered sentinels null — no
gates to dispatch" while a 7th sat set; that all-clear then authorised the SKIP
below, past the very gate it had not checked. Measured unseen: 2 stubs / ~9h
(zeta), then 15 MATERIAL self.md stubs / ~19h (bravo) — the latter ~5h from
expiring unnotified, breaking the guard-380 notify-after promise. A present
consumer phase and an absent registry entry each look correct in isolation, and
the count in the all-clear line is the only place the mismatch shows. So: when
adding a gate, the registry entry is not bookkeeping that follows the real work —
it IS what makes the gate exist. And when reading the all-clear, read the COUNT,
not just the word "all".
```

## 0-pre verified clears

Skill: ## Phase 0-pre: Tree-Debt Critical Gate (g-115-81, source-dispatch g-1, lines 503-516 at dcfa8896f6.

```text
Clear signal after handling (one-shot; next iteration's drift gate or
learning-gate re-sets if still indicated).

Routed through verified-wm-set.sh (write -> read-back -> assert -> retry
once, loud on failure) rather than a bare wm-set (g-115-3698). The clear
was fire-and-forget: a transient wm-set failure left the sentinel SET and
the redirect discarded the error, so the gate re-armed and the ritual
re-fired against already-handled state. Observed on pending_phase_6_spark,
where `set_at` was unchanged — proving no producer had re-armed it and the
clear had simply not landed. Re-running the identical command unsilenced
returned rc=0. rc is not sufficient on its own here (the same
rc=0-that-did-not-land shape is recorded for other stores), which is why
the wrapper owns the READ-BACK. The same rationale applies to every clear
in this file; it is stated once, here, rather than six times.
```

## 0-pre2 guarded write-and-clear

Skill: ## Phase 0-pre2: Experience Archival Gate (rb-428), lines 562-588 at dcfa8896f6.

```text
WRITE + CLEAR AS ONE GUARDED STEP (g-115-4177). Do NOT hand-compose
`experience-add.sh ... ; wm-set.sh <slot>` — that shape is the defect, and
`&&` does not fix it: experience-add.sh can exit **rc=0 while REFUSING the
payload** (see aspirations-spark's verbatim_anchors note — a bare-string
anchor list is refused, and guardrails-add.sh was measured doing the same
over an invalid `applies_to`). Exit status is therefore not proof the
record landed, so the read-back is mandatory and the primitive owns it.
The primitive runs the write, re-reads it, and clears ONLY if BOTH pass;
on any failure it leaves the sentinel SET with a diagnostic naming which
check failed, so the obligation re-surfaces next iteration (fail-CLOSED).
This also satisfies guard-1870 mechanically — the clear is issued as its
own invocation, never sharing a Bash call with the write it gates.
Measured six times before this existed; the last three within ~30h by an
agent that had documented the failure each time, which is why the
corrective is wiring rather than another encoded rule (rb-745, guard-232).
`.raw`, NOT `.json` — the extension is the bulk-junk marker (temp-store.md).
This payload is spent script I/O: the knowledge lands in the experience
store via the consuming script, and the leftover file carries nothing.
A bare `.json` here is never decided in bulk: each one waits for a
review by hand as a possible working doc, so it is the one suffix
that piles up — guard-1101 / guard-1034 / guard-3260 all
prohibit exactly this write. THIS LINE PRESCRIBED IT ANYWAY, which is why
the population kept growing while three guardrails said not to: a
guardrail cannot outvote the instrument it guards (guard-1984). Measured
2026-08-12 (zeta, 6.8.0-137-generic): 2916 of 3095 non-drained
files in one agent's temp/ root were scratch `.json`, ~1 month deep, and
this gate contributes one on every firing, for every agent.
```

## 0-pre2.5 evolution-stub gate

Skill: ## Phase 0-pre2.5: Evolution-Stub Finalize Gate (g-115-2180, rb-428 fa, lines 613-624 at dcfa8896f6.

```text
**Why this gate exists.** `evolution-record.py` writes an `awaiting_completion`
stub on every `self.md` / `program.md` edit. The LLM is then supposed to call
`evolution-complete.sh`, which records the WHY and — for a MATERIAL `agent_self`
change — fires the **guard-380 user notification**. *Nothing ever prompted that
call.* 24h later `evolution-stub-expiry.py` honestly transitions the stub to
`expired` (it refuses to fabricate a rationale, which is correct — see its
docstring). Measured 2026-07-14: of 65 material Self edits fleet-wide only
**11 (17%)** ever reached the user; **22 EXPIRED unnotified** — the agent's
identity changed and the user was never told. On 2026-04-22 the user explicitly
traded "ask first" for "notify after, revert if wrong"; the notify-after half was
silently not executing, which made the autonomy unearned. This gate is the
missing PROMPT; the expiry sweep remains the honest fallback.
```

## 0-pre3 dispatch record

Skill: ## Phase 0-pre3: Fresh-Eyes-Code Dispatch Gate (g-115-281), lines 722-733 at dcfa8896f6.

```text
(g-115-5323) Durable, cross-agent record of THIS dispatch. Until this line
existed, merged_payloads reached NO durable store: it lived only in the WM
slot cleared on the next line, and in an iteration-close stderr banner that
is invisible whenever that script runs backgrounded (guard-772) — which it
routinely does. That is why g-115-4254 accumulated ZERO observations in the
8 days after it was filed while dispatches were demonstrably happening.
merged_payloads absent or 1 = unmerged; >=2 = merged (fresh-eyes-sentinel-merge.py).
Pass null when the key is absent — absence IS the unmerged reading, and the
sample needs it as the baseline, so do not omit the row for lack of a value.
EMITTED BEFORE THE CLEAR on purpose: an interrupt after this line costs one
duplicate row, which is self-describing and harmless; emitting after the
clear would lose the observation outright, which is the defect being fixed.
```

## 0-pre4 dispatch stamp

Skill: ## Phase 0-pre4: Metric-Encoding Dispatch Gate (g-115-724, rb-917), lines 784-791 at dcfa8896f6.

```text
Stamp consumer-dispatch timestamp BEFORE clearing — the stale-sentinel-canary
is consumption-aware for this sentinel (g-115-1746), keyed on
force_metric_encoding_last_dispatch. Advancing it on ANY handling (encode-and-
clear here, OR a guard-655 justified no-dispatch clear when the candidate node
is partner-attributed/phantom) tells the canary the consumer kept up, so a
keeping-up consumer no longer false-fires the "stale sentinel set for N
iterations" Investigate. Stamp FIRST for interrupt safety (mirrors Phase
0-pre / Phase 0-pre3).
```

## 0.5b pre-probe retrieval

Skill: ## Phase 0.5b: Blocker Resolution Check, lines 638-643 at 8785d295f5.

```text
Pre-probe retrieval (G5 / R7): load prior probe-attempt RB before
firing the canonical companion script. Without this, repeated
blocker re-probes use the same synthetic shape session after session
and miss the canonical-probe lesson encoded in rb-246 / guard-147.
Per .claude/rules/retrieve-before-deciding.md decision point 4
("re-probing a blocker") and .claude/rules/probe-with-canonical-code-path.md.
```

## 0.5b.0.5 no precondition

Skill: ## Phase 0.5b: Blocker Resolution Check, lines 1193-1203 at dcfa8896f6.

```text
NO known_blockers PRECONDITION (g-115-4328). This call used to be gated on
`IF known_blockers is non-empty`, which made the sweep unreachable in exactly
the state it exists for: blockers live in TWO stores — the ephemeral per-agent
`known_blockers` WM slot AND the durable `blocker_ref` on the goal record — and
measured 2026-08-01 all five agents read `known_blockers=null` while six
non-terminal goals carried a live `blocker_ref`. Gating on the empty store meant
the script never ran, so widening what it can SEE would have shipped inert
(guard-1943: a green suite certifies the FUNCTION, never the WIRING).
The script now enumerates both populations itself and is cheap + safe when both
are empty (it exits reporting total_blockers: 0), so the precondition belongs
inside the script, not here. Meter tier `medium` still gates it under pressure.
```

## 0.5b.1 legacy blocker shape

Skill: ## Phase 0.5b: Blocker Resolution Check (0.5b.1), lines 700-713 at 8785d295f5.

```text
LEGACY-SHAPE TOLERANCE (g-115-3348). The documented schema
(handoff-working-memory.md) names these `blocker_id` and
`detected_at`, and both writers now emit them. But blockers
created BEFORE that fix are live in working memory carrying
create-blocker.py's `id`/`created_at` instead. Normalize ONCE
here so every read below keys on one name -- previously
blocker.detected_at was absent for those, so age_hours was
undefined and this entire escalation could never fire, while
blocker.blocker_id was None so the cooldown lookup could never
match the real id string /notify-user Step 3 writes.
Do NOT "fix" this by flipping the reads to id/created_at:
infra-health.py streak blockers correctly use blocker_id and
would break. Bounded migration shim -- removable once fleet
blockers have cycled.
```

## 0.5b.1 re-send cooldown

Skill: ## Phase 0.5b: Blocker Resolution Check (0.5b.1), lines 718-724 at 8785d295f5.

```text
Re-send cooldown uses re_escalation_hours (default 24), NOT blocker_age_hours
(first-fire age only). Before g-115-2400 blocker_age_hours served both roles,
so the protocol letter demanded a repeat email every 2h (effective 1h with the
meta override) for a standing human-gated blocker — a cadence no session obeyed,
producing the silent-skip-judgment pattern instead. Coverage entries appended by
/notify-user Step 3 (any outbound notification naming the blocker_id, e.g. a
completion-report digest) count as escalations here — newest sent_at wins.
```

## 0.5b.1c why it exists

Skill: ## Phase 0.5b.1c: User-Blocker Digest Escalation (g-115-3926), lines 1321-1329 at dcfa8896f6.

```text
Measured 2026-07-29 — g-326-70 (HIGH, `participants:[agent,user]`, blocking
g-326-63 and g-250-227 under a ship-gate milestone) accumulated 10+ board posts
from two agents in one day while `proactive_escalation_log` stayed EMPTY and the
user was never told. The sibling sweeps each miss it for a correct reason:
0.5b.1b matches an `origin_signal` prefix (this goal's is `unblock:g-326-63`);
0.5b.2 walks `blocked_by` edges (a physical human action has no goal-id to
depend on); 0.5b.2b matches `handoff_to` (unset). The guard-1802 / guard-1890
family: a union of predicates strictly narrower than the population, where every
sweep reports clean forever.
```

Note added at move time: this block was moved whole; nothing of it stays in the skill, which keeps only the pointer to this section.

## 0.5b.1c digest contract

Skill: ## Phase 0.5b.1c: User-Blocker Digest Escalation (g-115-3926), lines 1342-1388 at dcfa8896f6.

```text
Population is IMPORTED from audit-user-to-agent.py's
`_find_user_participant_goals` (non-terminal + `user` in participants) — never
re-derived here. A second copy of that predicate is exactly how guard-1802's
narrow-predicate hole appeared (the old `participants == ["user"]` form had a
live candidate set of ZERO against 28 real goals).

ONE DIGEST, NOT N EMAILS (reclaim-routed-work.md rule 5). All eligible goals
produce ONE email, oldest first (measured 2026-08-08: 36). A per-goal send
would train the recipient to
filter the sender — a louder version of the silence this phase fixes. The user
reinforced it from their side (D4): "I want more than one goal per email".

THE TRIGGER IS A FIXED 72h SCHEDULE, NOT AN AGE CROSSING (D2, g-115-4963).
It fires when `cadence_hours` has elapsed since the LAST DIGEST — goal age
decides nothing and there is no per-goal cooldown, so anything still waiting
on the user is on every digest until it is discharged. Re-introducing an age
predicate rebuilds the unpredictable ping in slower clothing, which is the
failure the directive names. User's stated value: "Predictable is usually less
stressful than rare."

AN EMPTY LIST STILL SENDS — the short all-clear (D3): "yes, I do like this, it
would give me comfort". Silence is the regression, and it is invisible: a
skipped send and a quiet week produce the same empty inbox.

Category is `blocker` for a populated digest — it is a status report about a
real block and selects the SendErrorAlert transport. The all-clear sends as
`info` instead: routing "nothing needs you" through an error alert would
deliver the comfort email as an alarm.

Goals whose origin_signal marks deliberate user routing (asp-314's park) are
REPORTED with reason=deliberate_user_routing, never emailed — nagging a
deliberate choice is the wrong correction, and a silent skip would be
indistinguishable from a clean sweep.

No schedule marker is recorded when delivery FAILS — marking the clock for an
email that never sent would start the next window from a send that did not
happen and suppress the retry for a full cadence.

Fail-open at every layer EXCEPT the schedule gate, which fails CLOSED: this
phase runs on every loop iteration, so an unreadable clock failing open to
"send now" would mail the user on every iteration. Always exits 0.

JSON output carries scanned/eligible/applied/all_clear/unknown_age,
schedule{due,reason,read_ok,hours_since_last_digest,hours_until_next} and
delivery{attempted,shape,ok,...}. Read `delivery`, not `applied`, to tell
whether anything was sent — on a sent all-clear `applied` is legitimately 0.
Cadence: core/config/aspirations.yaml → user_blocker_escalation.cadence_hours (72).
```

Note added at move time: the skill keeps the contract of this phase (population, one digest, the fixed schedule, the all-clear, the category, deliberate routing, the schedule marker, fail-open and the one fail-closed gate, the JSON output) in condensed form and drops the incident numbers and quotes above.

## 0.5b.2 phase-table row

Skill: ## Phase 0.5b.2: Dependency Timeout Escalation, lines 1397-1403 at dcfa8896f6.

```text
This was the LAST escalation phase still LLM-iterated, and the ONLY one absent
from the phase table above -- no row meant no sweep name, no tier, no meter
accounting, so it was invisible to the very mechanism that decides what
survives context pressure. Measured consequence: the escalation log was empty
fleet-wide while 8+ dependency-blocked goals sat past the 36h threshold (ages
up to 1693h). This phase is the fleet's only automated path from a stuck
dependency to the human, and it had never fired.
```

Note added at move time: this block was moved whole; nothing of it stays in the skill, which keeps only the pointer to this section.

## 0.5c.1 starved report

Skill: ## Phase 0.5c.1: Recurring-Goal Starvation Detector (g-115-3921), lines 1682-1702 at dcfa8896f6.

```text
Reports EVERY starved recurring goal (age > 7 x interval and > 3 x basis) but files at most ONE
Unblock per run, worst overdue-ratio first, deduped on the exact
origin_signal `unblock:recurring-starved-<goal-id>`.

Read the SUMMARY LINE, not just the FILED line. The cap bounds what is
filed, never what is found: first run reported 22 starved and filed 1. A
count that stays high across iterations is the finding — 8 of those 22 were
echo's own asp-001 lane, all stopped within a 4-hour window on 2026-07-25
and unfired for 5 days, which is one common cause rather than 8 independent
starvations. Filing per-goal for a cluster like that fragments one
diagnosable finding into N undiagnosable ones.

Two evidence gates, both reported in the summary (guard-138 — a clock-only
staleness heuristic must be paired with evidence before it acts):
  basis_suppressed=N — declared interval_hours is frequently aspirational,
    so the multiple is taken against max(interval, demonstrated p50). Do NOT
    quote a declared-interval ratio as urgency without checking the basis
    column: g-115-22 declares 6h against a ~30h demonstrated cadence.
  shelved=N — a goal whose preconditions/fire_when currently FAIL is parked,
    not starved. Same evaluator and same gate-gathering as Phase 0.5c.
Fail-open: always exits 0.
```

## 0.5e cadence battery

Skill: ## Phase 0.5e: Skill-Invocation Cadence Battery (g-115-2984, fix for g, lines 1707-1721 at dcfa8896f6.

```text
ONE call runs the cadence gate checks for the SIX skill-invocation cadences —
fresh-eyes-review (0.5e, 25 goals), fresh-eyes-program (0.5e.5, 100),
fresh-eyes-tree (0.5e.7, 200), felt-sense (0.5f, 75), curriculum (0.5i, 24h),
evolution (0.5j) — and reports which FIRE. This REPLACES the six separate
per-phase `<cadence>-cadence-check.sh` gate calls (the old Phases
0.5e/0.5e.5/0.5e.7/0.5f/0.5i/0.5j, now collapsed here). Starvation class it
kills: felt-sense (0.5f) starved 3 days / 581 goals because the LLM abbreviated
its phase under context pressure — the gate was never run, so the ritual was
never invoked (g-115-2982 REFUTED the budget-meter mechanism; the non-fire at
diff 581≫cadence 75 proved the phase was never invoked). Same pattern as
precheck-sentinel-battery (g-115-2303) + orchestrator-entry-battery (g-115-2550):
post-autocompact, "run the cadence battery" is the ONE line that must survive
summarization; the battery's output re-derives the full cadence set from
`core/scripts/_cadence_registry.py` (SSOT) so a cadence can never silently fall
out of the protocol.
```

Skill: ## Phase 0.5e: Skill-Invocation Cadence Battery (g-115-2984, fix for g, lines 632-634 at e411424f65.

```text
The battery's output
re-derives the full cadence set from `core/scripts/_cadence_registry.py` (SSOT)
so a cadence can never silently fall out of the protocol;
```

Note added at move time (LLM-reduction item 440): the skill keeps the first sentence, which lists the seven cadences and is pinned by test_cadence_registry_dispatch.py, and the post-autocompact line.

## 0.5e battery scope

Skill: ## Phase 0.5e: Skill-Invocation Cadence Battery (g-115-2984, fix for g, lines 639-643 at e411424f65.

```text
l1-skew self-acts (posts findings to
the board inside its own script, so it cannot starve via the skill-skip mode);
health-regression has a multi-step verify/verdict/revert flow that does not fit
the uniform "gate → exit 0 → invoke one skill" shape. Both sit outside the
skill-invocation-skip starvation class this fix targets.
```

Skill: ## Phase 0.5e: Skill-Invocation Cadence Battery (g-115-2984, fix for g, lines 645-652 at e411424f65.

```text
This paragraph
read "health-regression is DORMANT (collect-only)" until 2026-07-30; that premise
expired on 2026-07-14 when `health_regression.mode` advanced to `full` under
explicit user authorization (verified: `health-regression-check.sh --json` returns
`"mode": "full", "calibrated": true`). The exclusion never rested on dormancy —
it rests on the multi-step SHAPE above, which is unchanged and still true. The
trap is that a reader who notices the subsystem is live may read the stale reason
as lapsed and add it to the battery, where its three-call flow does not fit.
```

Note added at move time (LLM-reduction item 440): the skill keeps the scope sentence ("are NOT in the battery — they keep their own phases below") and the bold "Do NOT re-derive health-regression's exclusion from its mode." that opened the second paragraph, so "This paragraph" above is that one, and "the multi-step SHAPE above" is health-regression's flow in the first block. The verify-learning check health-regression-mode-vs-prose reads this file for its unretracted-DORMANT scan.

## 0.5e dispatch notes

Skill: ## Phase 0.5e: Skill-Invocation Cadence Battery (g-115-2984, fix for g, lines 662-666 at e411424f65. Comment on the SKIP condition.

```text
It read
"all 6" here until 2026-08-02 (g-115-4691 added a 7th) — a hardcoded count
in the SKIP condition silently stops matching the moment the registry
grows, which is guard-1715 (an enumerator's all-clear is bounded by the
population IT declares, not the one the reader remembers).
```

Skill: ## Phase 0.5e: Skill-Invocation Cadence Battery (g-115-2984, fix for g, lines 686-693 at e411424f65. Comment on the strategic-scan row.

```text
whichever fires first
stamps it (Phase S5, the single writer per guard-155)
and the other sees a fresh stamp and no-ops. Same
pairing evolution uses with Phase 8.8.
Phase 1.5
keeps goal_cadence + recurring_settling, which can
only fire SOONER — so the 4h bound enforced here is
what makes starvation structurally impossible.
```

Skill: ## Phase 0.5e: Skill-Invocation Cadence Battery (g-115-2984, fix for g, lines 696-699 at e411424f65. Comment on the evolution row.

```text
its MANDATORY final write stamps last_evolution_at_time +
bumps evolutions_this_session (loop-state-bump-counters
--evolution-fired), keeping it idempotent with Phase 8.8
and respecting global.max_evolutions_per_session
```

Skill: ## Phase 0.5e: Skill-Invocation Cadence Battery (g-115-2984, fix for g, lines 704-705 at e411424f65. Comment on the curriculum row.

```text
Moved there by LLM-reduction item 70, since only a
curriculum FIRE needs them.
```

Note added at move time (LLM-reduction item 440): these were comments in the dispatch block, so the comment markers are removed, and the line above each block names the row it annotated. In the strategic-scan block the stamp is last_strategic_scan; in the curriculum block "there" is core/config/precheck-modes/curriculum-dispatch.md and "them" is the curriculum-cadence.sh call and its /curriculum-gates routing. The skill keeps, for the count, that `<N>` is the registered count and is read, never carried; for strategic-scan, the idempotence with orchestrator Phase 1.5 via last_strategic_scan and that the gate is the TIME trigger only. The evolution comment moved whole, because the per-cadence ritual list under the dispatch block already says evolution is idempotent with 8.8 via the shared `last_evolution_at_time` stamp.

## 0.5e cadence rituals

Skill: ## Phase 0.5e: Skill-Invocation Cadence Battery (g-115-2984, fix for g, lines 1829-1846 at dcfa8896f6.

```text
Per-cadence rationale (the ritual is unchanged — only the CHECK moved into the
battery):
- **fresh-eyes-review** (25 goals): portfolio-direction briefing (Self still
  right? right problems?), archived to `agents/<agent>/temp/`. Distinct from
  sq-012 + strategic-scan S3b. See `.claude/skills/fresh-eyes-review/SKILL.md`.
- **fresh-eyes-program** (100 goals): The Program shared-purpose briefing
  (is `world/program.md` still right? have the Selfs drifted?). See
  `.claude/skills/fresh-eyes-program/SKILL.md`.
- **fresh-eyes-tree** (200 goals): L1 taxonomy briefing (are the L1s still the
  right top-level cuts?). See `.claude/skills/fresh-eyes-tree/SKILL.md`.
- **felt-sense** (75 goals): structured 7-lane self-audit; material Self findings
  route through guard-380 post-notification, cosmetic findings journal only. See
  `.claude/skills/felt-sense-checkin/SKILL.md`.
- **curriculum** (24h, g-115-1801): read-only gate re-eval so the stored snapshot
  never goes stale; guard-33 — promotion routes ONLY through /curriculum-gates.
- **evolution** (g-115-2240): precheck-side net so recurring-heavy sessions
  (which bypass Phase 8.8) don't starve evolution; idempotent with 8.8 via
  the shared `last_evolution_at_time` stamp.
```

Note added at move time: the skill keeps one line per cadence naming the skill that defines its ritual; the descriptions of what each ritual produces stay here.

## 0.5g.7 drain phase

Skill: ## Phase 0.5g.7: Completed-Not-Closed DRAIN (bounded per-iteration obl, lines 1865-1875 at dcfa8896f6.

```text
Phase 0.5g.6 REPORTS the backlog on a cadence; this phase CONSUMES it, a few
goals per iteration, as an obligation the reducer discharges before selecting new
work. It exists because the report had no consumer that the loop was bound to:
measured 2026-08-16 (alpha reducer), 360 of 361 open alpha
claims were finished work nobody closed (7 worker SIDs, 261 held by dead Bodies,
claim ages to 218h), the cadence lane had fired and posted the whole time, and
the recurring drain goal g-115-6337 (12h) lost in the selector to fresher work.
The population is a guard-4000 class: a KEEP that never consults age grows
without bound. Two things fix it together — worker-loop Phase 4a now closes each
unit at end of unit (so steady-state inflow is ~0), and THIS phase drains what
still lands here (crashed Bodies, pre-fix backlog, Phase 3.7 STRANDED holds).
```

## Entry battery

Rationale, composition contract, worker-vs-reducer meter split: the
`core/scripts/iteration-open.py` docstring; dark-window trace and
execution-record design: `core/scripts/precheck-medium-battery.py`.

## Invocation column

The **Invocation** column is the exact command (g-115-6207 — 4 of the names below did NOT resolve to a runnable command by name alone, and every one of those failures prints to stderr and exits non-zero, which a batched `2>/dev/null` loop renders as an empty-stdout all-clear). The always-run rows' standalone fallback scripts DO exist independently and are what a blind battery falls back to; the column half is not a duplicate. Every invocation in the table was run 2026-08-14 with rc recorded (report forms).

## 0a meter drop history

The former wall-clock drop path was REMOVED
(g-115-1489: `elapsed` measured LLM latency between calls, not script cost).

## 0.5.0-pre signal-refresh

The hook slot is read by goal-selector criterion 7d (`user_signal_boost`); with no snapshot the scorer adds zero, so an absent convention is correct fail-open.

## 0.5b.8.5 sweep surface

The three sweeps (0.5b.6/7/8) mutate a goal's status to a TERMINAL value but nothing surfaces it — a swept goal leaves BOTH the selector candidate list AND its blocked list (rb-4149), so the filer never notices. Canonical incident (2026-07-19): 7 goals silently skipped for days, one a heartbeat-writer fix whose absence had already produced a live near-miss. This consumer reads the EXISTING per-sweep metrics logs (no sweep edits — decoupled, single-source-of-truth) and surfaces apply-mutations newer than a per-agent watermark. ALWAYS-RUN (no budget meter): a visibility surface must never be dropped, else the invisibility bug returns. Cheap (3 tail reads + a watermark r/w); quiet on the common empty case. `--announce` is own-only because, with per-agent watermarks, an un-filtered announce would have every agent re-announce the same mutation (N board posts); the stdout header line surfaces ALL new mutations to this agent (that IS the cross-agent visibility), and the board post is the single cross-agent notification, made once by the applier.

## 0.5e read-only battery

The battery is READ-ONLY (the cadence checks only read goal-count vs last-fire)
and does NOT read the budget meter — the checks are cheap, so the meter's
tight-zone `deferrable` drop is applied at DISPATCH time here (gating the
EXPENSIVE skill invocation, not the cheap check).

## 0.5g.7 disposition protocol move

The per-row protocol was moved word for word to `core/config/precheck-modes/cnc-drain-disposition.md` by LLM-reduction item 70, so an iteration whose slate is empty does not load it.

## Cross-references

- `.claude/skills/aspirations-precheck/SKILL.md` — the skill these blocks were moved from.
- `core/config/aspirations-precheck-digest.md`, `-2.md` and `-3.md` — the phase bodies, in three parts that each fit one Read (`load-precheck-digest.sh <N>`).
- `core/config/rationale/precheck-gates.md`, `core/config/rationale/always-run-battery.md`, `core/config/rationale/owed-close-sentinel.md` — sibling rationale for the gates and batteries above.
