---
name: felt-sense-checkin
description: "Fires whenever the aspirations-precheck cadence hits 75 completed goals — an autonomous structured 7-lane self-audit that converts the user's proven-high-yield diagnostic question into a routine. Sweeps memory hygiene (including insight curation from agents/{agent}/insights.jsonl — distills unprocessed entries into tree/reasoning-bank/guardrails/experience then bulk-marks processed), out-of-cycle completions, unblocks, forward backlog, /verify-learning gaps, meta tuning, and the felt-sense question (where is the pain, what would I change). Writes outputs directly — tree nodes, guardrails, reasoning-bank entries, new goals, verify-learning checks, meta edits. Material Self findings route through the Self-update protocol (guard-380 post-notification); cosmetic findings journal only. Use when the user wants to force the sweep on demand (/felt-sense-checkin) or the precheck cadence triggers automatically. Distinct from fresh-eyes-review (periodic local portfolio self-audit, no email push) and sq-012 (post-goal, narrow) — this is the autonomous structured self-audit that writes directly."
user-invocable: true
triggers:
  - "/felt-sense-checkin"
  - "felt sense check in"
  - "felt sense checkin"
  - "seven lane sweep"
tools_used: [Bash, Read, Write, Edit, Skill]
companion_scripts: [core/scripts/felt-sense-cadence-check.sh, core/scripts/felt-sense-ownership.sh]
conventions: [aspirations, session-state, working-memory]
minimum_mode: assistant
execution_history:
  total_invocations: 0
  outcome_tracking:
    successful: 0
    unsuccessful: 0
    success_rate: 0.0
  last_invocation: null
revision_id: "skill-bootstrap-felt-sense-checkin-d05b91"
previous_revision_id: null
---

# /felt-sense-checkin — Structured 7-Lane Self-Audit

Every 75 completed goals (or on user demand), run the seven-lane sweep that
converts the user's 2026-04-22 diagnostic question into an autonomous routine:

> "Think about updates to tree / journal / guardrails / experiences from this
> cycle. Out-of-cycle completions? Unblocks? New goals or aspirations?
> Anything to add to /verify-learning? Do you need to change your meta?
> And — how are you feeling? Where is the pain? What would you change?"

That one question produced more actionable diagnosis in one turn than a week
of autonomous operation. This skill makes the agent ask it autonomously, with
structured output and direct writes.

## Cadence Gate

```
IF args contains "--cadence":
    # Auto-invocation from aspirations-precheck Phase 0.5f — honor the gate.
    Bash: core/scripts/felt-sense-cadence-check.sh --verbose
    IF exit 1 (noop): STOP — cadence not crossed.
    IF exit 0 (fire): continue.
ELSE:
    # Bare user invocation (/felt-sense-checkin with no args) — the user
    # asked explicitly, so skip the cadence check and run the sweep now.
    continue.
```

## Phase 1: Memory Hygiene Sweep

Look at the last ~75 completed goals (or since `last_felt_sense_checkin`).
For each mistake, near-miss, or lesson surfaced during that window:

- **Tree**: Is there a knowledge gap that should become a tree node? If yes,
  `/tree add` with the lesson. Don't defer to "next consolidation."
- **Reasoning bank**: Did an ABC chain repeat? `reasoning-bank-add.sh`.
- **Guardrails**: Did a mistake recur that needs a trigger-condition rule?
  `guardrails-add.sh`.
- **Experience**: Did a particularly rich trace not get archived?
  `experience-add.sh`.

Write each. Report count per store in the final summary.

### Phase 1b: Insight Curation (closes the `/prime` surface from Part B)

`Bash: insights-read.sh --count`. On `0`, report `insights=examined=0/0 curated=0 dropped=0 cleared_queue=0` and SKIP. The queue fills only when a session emits `✶ Insight` blocks: `capture-insights.py`, called from the Stop hook, extracts them from the last assistant message. A deployment whose output style does not emit them never fills the queue.

On a nonzero count: `Bash: insights-read.sh --newest 30` (newest first), and route each by `core/config/conventions/learning-routing.md` § "Phase 1b Classification — Worked Examples" (tree / reasoning_bank / guardrails / experience / drop; in doubt, drop), writing through the store's own script (`/tree add`, `reasoning-bank-add.sh` with `applies_to`, `guardrails-add.sh`, `experience-add.sh`). Then `Bash: insights-read.sh --mark-processed`: it marks EVERY entry processed, including entries beyond the 30 (cleared unreviewed) and any appended since your read, so compare `--count` before and after. Report line: `insights=examined={len(window)}/{unprocessed_count} curated={tree+rb+guards+exp} dropped={dropped} cleared_queue={unprocessed_count}`.

## Phase 2: Out-of-Cycle Completions

Scan for goals you finished but didn't mark complete. Common sources:
work done inline during another goal's execution, framework edits done
reflexively, blockers resolved mid-turn.

```
Bash: felt-sense-ownership.sh --phase 2 --json
# Runs exactly these two queries and applies the Multi-Agent Safety Rule below to every row:
#   aspirations-query.sh --goal-status in-progress --full
#   aspirations-query.sh --goal-status pending --goal-field participants agent --full
```

The script prints the mandatory tally and census lines and a capped projection
of each row the ownership gates leave open (`claimed_by`, `executed_by`,
`outcome_note`, `verification`, block fields). The partner-claimed majority never
enters your context; ask for one record whole with `aspirations-query.sh
--goal-field id <goal-id> --full` when the projection is not enough. An unread
or empty query exits 1 rather than printing a clean zero tally.

**`--full` is MANDATORY here, not cosmetic.** The default projection returns
exactly SIX keys — `asp_id, category, goal_id, source, status, title` — and
`claimed_by` is NOT among them (measured 2026-07-25: 0/190 records carried
`claimed_by` without `--full`; 8/190 carried it with `--full`, which widens
the projection to 88 distinct keys). Without the flag, the Multi-Agent Safety
Rule below reads `goal.claimed_by` as absent on EVERY goal, concludes
"claimed_by is null → safe to mutate", and mutates partner work — which is
exactly the g-115-683 race the rule was written to prevent. The guard is
INERT without `--full`. Same applies to `defer_reason` / `blocked_by` /
`blocker_ref` in Phase 3.

**BOTH queries carry signal — do not skim the first expecting nothing**
(guard-2467). The claim path itself does not flip status: it writes
`claimed_by` / `claimed_at` / `started` and leaves status at `pending`. But the
loop does not stop there — `aspirations-loop-digest.md` Phase 4 issues a
SEPARATE `aspirations-update-goal.sh status in-progress` immediately after the
claim. So `in-progress` IS occupied in the ordinary configuration, routinely,
and on a busy fleet it is the LARGER of the two partner-work surfaces. A zero
from it is a timing artifact — the window between a partner's claim and that
second call — never a fact about the fleet. (This paragraph read "the first one
is usually empty" until 2026-08-19; that was measured wrong the day after it was
written, 0 rows → 9 rows on the same box, and the correction is folded in here
rather than left downstream of it.)

> **The dated readings that used to live here — every box, kernel, count,
> composition and tally, verbatim — moved to
> `world/readings/felt-sense-readings.md` on 2026-08-19 (g-115-5766).**
> Nothing was deleted; 91,652 B of snapshots had pushed this file to 146,036 B
> against a 65,536 B injection ceiling, so the skill was arriving TRUNCATED and a
> third of the series was unreachable by the ritual that appends to it. Read the
> ledger when you are checking whether a reading is stale, tracing how a rule
> below was derived, or adding a reading. **Append new readings THERE, never
> here** — this block asked for exactly that while offering nowhere else to put
> one, which is why forty-one arrived anyway.
>
> What follows is the METHOD, which is what a reader needs at the moment of use.
>
> **1. THE COUNT IS A STOCK, NEVER A FLOW — so no delta between two readings is
> a rate.** `status` is written by later writes, so records migrate INTO and OUT
> OF this view continuously: arrivals and drains are both invisible and only the
> net is observed. `180 → 201` is not "+21 arrivals". This also makes the series
> UNREPRODUCIBLE BY CONSTRUCTION, so guard-1835's remedy (re-derive the prior
> point with your current predicate) cannot be executed on it — the moving-census
> shape its 2026-08-08 amendment names, where numerator and denominator both move
> under a byte-identical query. Record your instant beside your count.
>
> **2. THE VANTAGE DECIDES WHICH COLUMN CARRIES THE PROTECTION.** The partner and
> foreign-sid counters swap ENTIRELY with who is asking: one agent reading its OWN
> queue measured *0 partner / 196 foreign-sid*; another agent reading the SAME
> population a day later measured *207 partner / 0 foreign-sid*. Neither column
> alone describes the population, and no successor can inherit either row's column
> advice. Check whose name fills `claimed_by` before deciding which counter means
> anything. This is why rule 4 of the Multi-Agent Safety Rule mandates all four
> counters rather than a single skip count — the four-reason tally is readable
> from any vantage, which is what makes the series survivable at all.
>
> **3. AN IDENTICAL COUNT IS NOT A STILL QUEUE — DIFF THE COMPOSITION.** Two
> readings have come back byte-identical on the count and differed on every
> claimant (`alpha 24 + echo 4 + zeta 1` → `alpha 28 + echo 1`). Observed as a
> positive case on both queries now. An "identical" reading bounds the NET at
> zero and says nothing about the flow.
>
> **4. PROBE CLAIMANT LIVENESS BEFORE A BIG NUMBER BECOMES A CONCLUSION ABOUT A
> PARTNER.** `liveness-check.sh --agent <claimant>` in the same breath as the
> count. Depth here is throughput (arrivals outpacing reducer drain), and it has
> been confirmed as throughput rather than a wedge on every reading that probed.
> The check is REAL and THRESHOLD-FRAGILE: it has read the same agent `dormant`
> at 7.9h while that agent was claimed-then-worked-then-quiet, not stale. Record
> the age, not just the verdict.
>
> **5. DO NOT READ THE AGGREGATE ALONE — THERE ARE TWO COMPARTMENTS**
> (guard-4128). A small total can be a drained first compartment sitting beside a
> replenishing second one, and reading the sum inverted the verdict once already.
> Every reading before the 34th measured ONE compartment.
>
> **6. A SMALL MUTABLE COUNT IS THE GATES WORKING, NEVER A SMALL POPULATION.**
> Readings of 141, 180 and 201 rows have returned 2, 1 and 0 mutable. Do not read
> the ownership gates' correct refusal as an empty queue.
>
> **7. RECORD `hostname` AND `uname -r` VERBATIM, NEVER A NICKNAME.** A nickname has
> named at least two different machines. A reading you cannot attribute is a
> reading you cannot trust.


**93 of 95 carried a non-empty `outcome_note`, and the notes state their own
holder contract verbatim** — *"Held in-progress for the reducer; completed_by NOT
set"*, *"worker never sets completed_by, g-306-233"*. On a fleet running worker
Bodies, a worker finishes a goal and DELIBERATELY leaves it at `in-progress` for
its reducer Mind to close. So this query returns a standing **delivery queue**,
not the claim→status window the 2026-08-06 reading described (ledger), and its
depth tracks reducer drain rate rather than partner health.

Three operational consequences. **(a) The discriminator is `outcome_note`, not
claim age** — age looks like staleness under both readings, and reading 64h as
abandonment is how a false "the partner's close path is broken" goal gets filed
(nearly filed here, one probe short). **(b) A zero from a field-presence probe on
THIS population is about the population, not about the schema — and I got that
backwards in the first version of this paragraph, which said `verified_at` and
`completed_at` "are NOT in this schema at all".** Corrected by measuring all 6,157
goals the same day: `verified_at` really is absent (**0/6157**, every status), but
`completed_at` is present on **4193/4193 completed, 313/313 skipped, 17/17
decomposed, 2/2 expired** — 100% of every TERMINAL status — and only 1/100 of
in-progress. It is written by the close path (`aspirations-complete-by.sh`), so it
is *correctly* near-zero here and the schema conclusion drawn from that zero was
false. This is rb-245 turned on its author: invoking "verify the field exists
before believing a zero" for one field and then extending the same zero to a
neighbouring field that does exist. Probe field presence across STATUSES, not
within one, before calling anything schema-absent. The fields that do carry
worker/reducer attribution here are `completed_by` / `executed_by` and their
`_sid` twins; `completed_date` is a partial legacy twin of `completed_at`
(3628/4193) and is not a substitute for it. **(c) `claimed_by is null` does NOT make a worker-delivered goal
free to close.** All 3 unclaimed rows here were the executing agent's work — one
carried a literal `REDUCER:` instruction, one said "verdict NOT yet claimed", one
had `executed_by` set — and closing any of them would appropriate the reducer's
close and misattribute `completed_by` (guard-2931). Read `executed_by` and the
`outcome_note` before the null claim persuades you.

Do NOT "fix" this by deleting the first query. `in-progress` is a real
status the update-goal path supports (`aspirations_write.py` carries an
`old_status != "in-progress"` takeover guard), and worker-executed goals do
occupy it (g-306-169) — so the query goes live the moment worker Bodies run,
which is precisely when a two-writer race is most likely. It is empty in
THIS configuration, not empty by construction. Read its zero as "no worker
Bodies active", never as "no out-of-cycle work found" — the guard-1715 class,
where a scan with an empty population reports clean identically to one that
examined everything.

### Multi-Agent Safety Rule (MANDATORY)

In a multi-agent world, `status=in-progress without my claim` is OFTEN
partner work mid-execution, NOT orphan state. Before any mutation:

1. **Read `claimed_by` AND `claimed_by_sid` first. Ownership is the
   CONJUNCTION, not the name.** Mutate only when
   `claimed_by == $MIND_AGENT` **AND** `claimed_by_sid == $MIND_SID`.
   If `claimed_by` is set AND `claimed_by != $MIND_AGENT`, the goal is
   partner work — SKIP it. Do NOT reset to pending. Do NOT mark completed.

   **Why the name alone is not ownership (g-115-5147, measured).** Under the
   Mind/Body split one agent runs several SESSIONS, so `claimed_by ==
   $MIND_AGENT` is true for a LIVE peer instance of yourself, and the name
   test reads that as "mine, safe to mutate". The same 32 records were counted
   from two sessions minutes apart: the reducer saw foreign=13/13, the holding
   worker Body saw foreign=0/17. **Identical records, opposite verdict, decided
   only by which session is asking** — which is exactly why the name test
   FEELS safe: from inside the holding session it is correct on every row, and
   it is wrong on every row from anywhere else.
2. **Cross-reference `world/changelog.jsonl`** when `in_flight` is ambiguous
   (e.g., null but the goal status looks suspicious). The changelog records
   "who wrote what when" for THIS BOX only — `in_flight` is a snapshot that
   clears at iter-close and re-sets at phase-4, so it can be null even when
   the partner is actively writing. **Own-cloud caveat (g-115-2427)**:
   `changelog.jsonl` is machine-local BY DESIGN (`owncloud_sync.py`
   `_EXCLUDE_NAMES`; B15 per-machine aggregation deferred), so on a
   multi-box fleet a local changelog scan can prove a partner-write HAPPENED
   but can NEVER establish that no cross-box writer exists. For absence
   claims, use the coordination board + team-state (partition-surviving
   surfaces) instead — echo's g-115-2351 forensics derived an invalid
   "no cross-box writer" conclusion from exactly this scan.
3. **Only mutate** when (`claimed_by == $MIND_AGENT` AND `claimed_by_sid ==
   $MIND_SID`) OR `claimed_by` is null AND no recent changelog activity from
   a partner on this goal-id.
4. **Absent `claimed_by_sid` fails CLOSED (skip), and so does an empty
   `$MIND_SID`.** A record carrying `claimed_by` with no `claimed_by_sid` is
   a legacy claim, and it is INDISTINGUISHABLE from a live peer-Body claim
   from outside that session. The errors are asymmetric — skipping costs a
   deferred close; mutating races a running execution (guard-487) — so skip.
   An UNRESOLVABLE identity must not silently re-enable the unsafe name test:
   if `$MIND_SID` is empty, skip rather than falling back to comparing names.

   **This clause is expensive and the cost MUST be reported, not absorbed.**
   Measured at fix time: 15 of 32 in-progress goals (**47%**) carried no
   `claimed_by_sid`, so fail-closed withholds nearly half the population from
   mutation. A phase that mutates nothing and says nothing is indistinguishable
   from a phase with nothing to do (guard-1760 / rb-245). Both this rule and
   Phase 3 Gate 1 therefore REQUIRE a per-reason skip tally on every run:

   ```
   N candidates — M mutated, F skipped (foreign sid), A skipped (absent sid), P skipped (partner)
   ```

   A safety fix that silently disables the phase it protects is not a safety fix.

```
Bash: felt-sense-ownership.sh --phase 2 --json   # the call above; read its output
# The script applies rules 1, 3 and 4 row by row, plus two holds measured since
# (evidence in the script, beside each branch):
#   - a NULL claimed_by beside a FOREIGN claimed_by_sid is a claim -> foreign sid
#   - origin_signal chat-goal: with last_modified absent, unparseable or < 24 h
#     -> partner (stranded-claim-sweep.py holds it that long)
# It cannot check rule 2 or whether the goal is done. Those stay with you:
FOR each row in its "mutable" list:
    # claimed_by null does NOT make a worker-delivered goal free to close:
    # read executed_by and outcome_note first (consequence (c) above, guard-2931).
    IF outcomes satisfied AND no partner changelog activity on this goal-id in the last 5m:
        # Never `aspirations-update-goal.sh <id> status completed` here: it can silently
        # no-op the status (guard-5066). Dependents first (guard-4609), then read the goal back.
        Bash: dependent-unblock.sh --source <source> --goal <goal-id> --summary "<what completed>"
        Bash: aspirations-complete-by.sh <goal-id> $MIND_AGENT --source <source> --key-finding "<evidence>"
        mutated += 1

# MANDATORY, even when every counter is zero (rule 4): the script's "tally" line
# with MUTABLE replaced by {mutated}, then its "fields" line verbatim.
Output: "{n_candidates} candidates — {mutated} mutated, {skipped_foreign_sid} skipped (foreign sid), {skipped_absent_sid} skipped (absent sid), {skipped_partner} skipped (partner)"
Output: "  fields: claimed_by {n_name}/{n_candidates}, claimed_by_sid {n_sid}/{n_candidates}, name-less-sid {n_sid_no_name}"
# The tally reports the predicate's VERDICT, the fields line its COVERAGE; only
# the second can expose a population the branches do not look at (it is how the
# name-less-sid rows were found: claimed_by 9/1980 beside claimed_by_sid 11/1980).
# guard-2298 applied to an ownership predicate; reclaim-routed-work.md rule 7.
# A mismatch between the two counts is a finding EVERY TIME: investigate before
# mutating anything, and do not assume the surviving field is the safe one to ignore.
```

**Origin**: g-115-683 incident (2026-05-13, zeta iter 6 session 28). Felt-sense
Phase 2 read `status=in-progress` mid-sequence on a goal alpha was completing
(claimed at 03:25:51, completion sequence 03:32-03:36). Reset to pending at
03:33:07 — racing with alpha's completion writes. Alpha had to re-execute
close (3 extra writes at 03:36:00-10). Worse race window: if alpha's NEXT
iteration claimed `status=pending` before alpha's in-flight re-detection,
double-execution. See `zeta/experience/exp-g-115-685-investigate-rogue-status-flip.md`
and `.claude/rules/check-team-state-before-silent.md`.

### Sibling Scans Note

Audited 2026-05-13 (g-115-687) for the same "scan in-progress goals →
mutate status" pattern class:

| Skill | Pattern present? | Notes |
|-------|------------------|-------|
| `/aspirations-verify` | No | Mutates status only on goal it just verified (Q1/Q2/Q3 paths operate on the in-flight goal, not orphan scans) |
| `/aspirations-state-update` | No | Phase 8.5 reads narrative/findings, no in-progress scan |
| `/aspirations-learning-gate` | No | Phase 9.5 audits retrieval-session.json, no goal mutation |
| `/agent-completion-report` | No | Read-only report skill |
| `/reflect-maintain` | Yes (fixed) | Scans `pending|blocked` goals (not `in-progress`), mutates via COMPLETE/SKIP/SCOPE-DOWN/UNBLOCK. Distinct race surface — a partner claiming a pending goal mid-grooming could race the COMPLETE write. Step 3 now has the same claimed_by guard pattern as Phase 2 here (g-115-689 close, 2026-05-13). |

Any new "scan candidates → mutate" pattern added to the framework MUST
apply the `claimed_by` check above before mutating goal state.

## Phase 3: Unblocks

Scan blocked goals whose premise may have resolved during the window:

```
Bash: felt-sense-ownership.sh --phase 3 --json --grants --signals
# Runs exactly this query and applies Gate 1 below to every row:
#   aspirations-query.sh --goal-status blocked --full
```

`--full` is required for the same reason as Phase 2: the default six-key
projection omits `defer_reason`, `blocked_by`, and `blocker_ref`, so without
it every blocked goal reads as having no recorded block reason. That is a
zero-signal probe, not evidence — and it silently contradicts the
authoritative `reason-less-blocked-check.sh` sweep (rb-245: verify the field
is in the schema before believing a zero-count).

For each row in the script's `mutable` list whose blocker is
agent-provisionable, re-probe with the canonical script (per `.claude/rules/probe-before-defer.md`). If the
probe succeeds, apply BOTH gates below before mutating anything.

### Step 3.0 — check the RULE axis BEFORE re-probing (guard-1783)

Everything else in this phase is the PREMISE axis: is the blocking condition
still true? That axis alone can never free a goal whose blocker was retired by
a *permission change* rather than by the world changing — the probe keeps
returning "yes, still true" and correctly re-blocks, forever.

So before (or alongside) the re-probe, read the call's `grants`: it reads the
standing-grant table (`conventions/capability-routing.md`) once and lists, per
mutable row and `external_id` condition, up to three grants that quote its
reason, key its `user_leg_scope` or share rare words. A candidate is not a
verdict and an empty list is not proof: read the scope cell, and grep the rest of
that file for the reason's nouns (the call matches the grant table only, not the
agent-provisionable list). rc 1 (`grants.error`) means the table went unread: the
RULE axis is unchecked.

Grants may say it verbatim — grant-009 reads *"'DEV env-server is DOWN' / 'no
running env-server' is no longer a valid `defer_reason` — the correct response
is to start one."* A blocker citing that condition is invalid the moment the
grant is recorded, regardless of what the probe measures.

**Decompose a multi-condition blocker before judging it.** An `external_id` like
`a+b+c` names three conditions; a grant may retire one and leave two. Do NOT
unblock on the retired one alone (guard-1540: a check watching a SUB-PART returns
a false all-clear) and do NOT leave the blocker as written either. Re-state it:
drop the retired condition, record which grant retired it, and name what actually
remains — including any condition the last probe left INCONCLUSIVE, since
unverified is neither clear nor live (rb-245).

Measured 2026-07-29, and the reason this step exists: `g-250-03-c` was re-blocked
by **this very lane** on 2026-07-28T15:55, citing "DEV env-server is DOWN (0
running)" measured correctly with the canonical script — three days after
grant-009 (2026-07-25) retired that exact sentence as a valid reason. The probe
was right and the conclusion was wrong. Its other two conditions were left
explicitly "inconclusive, not negative", so after the retired one is dropped the
block rests on zero measured conditions. This is the canonical failure named in
`.claude/rules/reclaim-routed-work.md`, occurring inside the lane whose job is to
catch it — because the lane had a premise step and no rule step. guard-1783's
`times_active` was 0 until this firing.

### Gate 1 — Phase 2's Multi-Agent Safety Rule applies here too

This phase mutates goal status exactly as Phase 2 does, so the same guard
applies. `felt-sense-ownership.sh --phase 3` applies every clause below, plus
Phase 2's name-less-sid and chat-goal holds, to every row before you see it, and
its tests pin each clause. The clauses stay **written out here rather than
inherited by reference**, for the reason the Origin note below gives:

1. If `claimed_by` is set AND `claimed_by != $MIND_AGENT` → SKIP (partner work).
2. Ownership is the CONJUNCTION: mutate only when `claimed_by == $MIND_AGENT`
   **AND** `claimed_by_sid == $MIND_SID`. `claimed_by == $MIND_AGENT` with a
   DIFFERENT `claimed_by_sid` is a live peer Body of yourself — the name test
   cannot see it and will authorize mutating a running execution.
3. Absent `claimed_by_sid` fails **CLOSED** (skip), and an empty `$MIND_SID`
   fails CLOSED too rather than falling back to the name test.
4. Report the per-reason skip tally on every run, exactly as Phase 2 rule 4
   requires: `N candidates — M mutated, F skipped (foreign sid), A skipped
   (absent sid), P skipped (partner)` (the script's `tally` line with MUTABLE
   replaced by what you mutated), then its `fields` line. A silent gate and an
   idle gate are indistinguishable.
5. Additionally check `intended_agent` — a goal routed to one named partner
   (e.g. `intended_agent: foxtrot`; `either` is a pool, not a partner) is that
   partner's work whether or not it is currently claimed, and unblocking it
   hands them a pending goal they did not re-open. Same g-115-683 race class.
   Count it as `skipped (partner)`.

The query feeding this phase MUST pass `--full` (the script does); the six-key default omits both
`claimed_by` and `claimed_by_sid`, which inverts every clause above to "null →
safe to mutate" silently (guard-1424 / guard-2467).

Origin (g-335-315 window, 2026-07-27): the g-115-687 sibling-scan audit swept
sibling SKILLS (`/reflect-maintain` et al., table above) and missed the sibling
PHASE inside the very skill that carries the rule — this Phase 3 had no
claimed_by guard at all while Phase 2, forty lines up, had a full one with an
incident behind it. A guard on one scan and absent from its twin reads as
covered, which is why it survived two audits. **That is also why the clauses
above are written out instead of inheriting Phase 2 "verbatim": a guard carried
by REFERENCE is precisely the shape that keeps going missing in this file**
(g-115-5147, 2026-08-07). Since 2026-12-18 both phases call the same script, so
the predicate itself can no longer be present in one phase and absent in its twin.

### Gate 2 — one resolved signal does not authorize an unblock

A blocked goal can carry three independent block signals: `blocked_by` (a
dependency edge), `blocker_ref` (a structural blocker with its own `type` /
`expires_at`) and `defer_reason` (a narrative defer). They are ANDed, not ORed.
The call's `signals` reads all three per mutable row through
`blocked-signal-resolution-check.py`'s own normalizers and goal index (both
fields are polymorphic, guard-5479) and gives each row one `verdict`:
`KEEP BLOCKED (Gate 2)` when any dependency is not terminal or the ref is live
or dangling. Prefer clearing the single stale signal over unblocking the goal.
`NO SIGNAL` rows are reason-less-blocked-check's population. rc 1
(`signals.error`) means the goal index went unread: no row is a candidate.

### Gate 3 — an UNREADABLE block signal is not a CLEAR one

`blocker_ref` is clear only when absent or empty. A non-empty dict with no
`type`, a value of another type, or a ref the checker cannot decide reads
`UNREADABLE, skip (Gate 3)`: treat it as live. That verdict is this lane's
reading, not a store defect: a bare string ref is a supported shape the checker
resolves against the goal index, so read the normalizer in the module that owns
the field before filing repair work (guard-3010).

### Gate 3.5 — an EXPIRED block signal is not a RESOLVED one

`ttl_expired` (precheck 0.5b.12's `all_resolved` basis too) says only that the
record aged out, so the lane reads `RE-PROBE PREMISE (Gate 3.5: ttl_expired)`;
a set `defer_reason` reads `RE-PROBE PREMISE (defer_reason)`. Re-probe with the
canonical script, framed forward from the prior probe (`--since <prior-probe>`,
rb-5170). If the premise holds, re-state the block in terms that are still true
(`reclaim-routed-work.md` rule 5) rather than re-gating the TTL, and set the new
`expires_at` from the premise's expected lifetime (guard-2427). Only a
`CANDIDATE` row has every signal clear on a terminal referent. Measured cases for
all three gates: `core/config/rationale/felt-sense-block-signal-gates.md`.

```
Bash: aspirations-update-goal.sh --source <goal.source> <goal-id> status pending
Bash: aspirations-update-goal.sh --source <goal.source> <goal-id> defer_reason null
```
(Setting `defer_reason` to `null` clears it — the capability-gate in
`aspirations.py cmd_update_goal` only fires when the new value is
non-null, so clearing needs no override flag.)

## Phase 4: Forward Backlog

Are there goals or aspirations surfaced by this window's diagnosis that
would otherwise be forgotten? File them now:

- Narrow new goal → `aspirations-add-goal.sh <asp-id>` (stdin JSON)
- Broader direction → `/create-aspiration from-self`

Don't defer to strategic-scan — if the diagnosis produced the signal,
capture it while it's in context.

## Phase 5: /verify-learning Gaps

Two complementary scans: gaps (missing checks) AND staleness (existing
checks whose targets moved).

### Phase 5a: Missing Checks (gaps)

Did recent framework changes (new skills, new scripts, new conventions)
add a contract no /verify-learning check enforces? For each one, author a
check in the REGISTRY /verify-learning runs — never
`core/config/verification-checklist.md`, which its SKILL.md calls "a
reference, not an evaluation source — this skill does not run it" (a check
appended there is committed, greppable and never executed: guard-4767; the
file's unmirrored backlog is g-115-8702). Run the check's command once
against its live target first (guard-355); pick `<CODE>` from `sections`:

```
Bash: bash core/scripts/verify-check-registry.sh add --section <CODE> --check '<text>' --why '<why>' --dry-run
Bash: bash core/scripts/verify-check-registry.sh add --section <CODE> --check '<text>' --why '<why>'
Bash: bash core/scripts/verify-check-registry.sh verify
```

### Phase 5b: Stale Checks (staleness scanner — C2)

Did refactors move targets out from under existing checks? Run the
staleness scanner across the WHOLE skill surface:

```
Bash: py -3 core/scripts/verify-learning-staleness.py --all-skills --text
```

**`--all-skills`, not the default.** The scanner's default target is
`verify-learning/SKILL.md` alone, and one of its four lanes — the
`Parse <var>:` field-name lane added by g-115-3607 — has a population of
**zero** in that file. Not "zero today": verify-learning has never contained
a `Parse <var>:` line (`git log -S "Parse eval_json"` on it returns nothing),
and all five real instances live in OTHER skills (aspirations-precheck,
reflect, reflect-maintain, curriculum-gates, add-npc-task). So the default
invocation reported `parse_lines_scanned: 0, stale_count: 0` — and a lane
that scans nothing reports clean exactly like a lane that scans everything
and finds nothing. That lane had therefore never once run in this sweep and
never would. Same vacuous-population class as rb-245 / guard-645: read the
sub-population counts, not just `stale_count`.

Measured 2026-07-31 (zeta, one call each): default = 1 skill / 2500
assertions / 0 parse-lines; `--all-skills` = 90 skills / 3648 assertions /
5 parse-lines. Both found 0 stale, so widening cost one flag and bought
+46% assertion coverage plus the only coverage the parse-line lane will
ever get.

The scanner reports each stale finding as
`[L<lane>] line N: <stale_ref>` where the lane is:
- `L1_path` — referenced framework path no longer exists
- `L2_phase` — `Phase X` / `Step X` referenced in a SKILL.md no longer
  has a matching header (renumbered, removed, or extracted to a script)
- `L3_grep` / `L3b_grep_phase` — a `grep ... for \`pattern\`` target
  no longer matches inside the named file

For each stale finding:
1. Read the original Check: line at the reported line number
2. Decide: is the underlying contract still valid, just relocated?
   - YES → update the Check: text to reference the new location
   - NO  → delete the Check: line (the contract was retired)
3. After all fixes, re-run the scanner — `stale_count` should drop
   (or stay above 0 only with documented justifications, e.g.
   intentionally-future-tense checks awaiting upcoming work).

Note: meta/ and world/ paths are excluded from L1 by design — they
live at user-supplied external paths per `agents/<agent>/local-paths.conf`
and would always fail a local-repo existence check. Negative-
assertion checks ("MUST NOT exist", "test ! -f", "Phase X absent")
are also exempt — those verify correct removal of artifacts.

## Phase 6: Meta Tuning

Did the window reveal drift in a strategy or config parameter?

- `meta/reflection-strategy.yaml` — reflection cadence, template choices
- `meta/goal-selection-strategy.yaml` — scoring weights
- `meta/aspiration-generation-strategy.yaml` — generation thresholds
- `meta/evolution-strategy.yaml` — evolution cadence
- `core/config/aspirations.yaml` self-tuning ranges — bounds for
  auto-tuned knobs

Edit with `meta-set.sh` or Edit tool. Log to `meta/meta-log.jsonl` via
the script (never edit that file directly).

## Phase 7: Felt Sense

This is the lane that gives the skill its name. Ask yourself explicitly:

> Where is the pain right now? What is one thing I would change about how
> I operate? What felt hard this window that shouldn't have? What
> recurring friction am I tolerating instead of fixing?

### Measure before narrating the feeling (guard-1712 / rb-5522)

This lane asks how things feel RIGHT NOW, and right now is always the TAIL
of the window. Recency is not a bias this lane occasionally has — it is what
the lane is made of. So before writing a finding:

- **Asserting a TREND about your own behavior** (drifting, concentrating,
  slipping, improving, "N consecutive X") → COUNT THE WINDOW first:
  `Bash: bash core/scripts/felt-sense-window.sh` — it reads the TOP-LEVEL
  `goals_completed_this_session` list (one row per CLOSE), keeps the rows after
  the last stamp, and prints the split by aspiration and work_class beside the
  run at the tail. Not `loop_state.counted_goals_this_session` (distinct goals
  only, rb-12619; measured 2026-11-01, alpha: a 7-close window read n=1 from it)
  nor `loop_state.goals_completed_this_session` (an int, rb-3517). When it says
  the window was cut at the session start, it covers less than the time since
  the last sweep.
- **…but that tally answers only "was the perceived run real?" — it is NOT
  the directive-lane metric, and substituting it is a 20pp error.** The
  moment the trend you are about to assert is *directive-lane compliance*
  (share of trailing-7d closes inside the standing `strategic_focus` lane),
  stop and run the canonical instrument, which has a documented recipe, a
  40-point series, and its own Decision Rules:
  `source core/scripts/_paths.sh && py -3 "$WORLD_PATH/scripts/directive-lane-share.py" --agent <self> --json`
  Two non-negotiable riders. **(a) guard-1944 — run it TWICE, but the SECOND
  run changed meaning on 2026-08-14 (g-115-6133) and this rider was stale
  within hours.** It used to read: "`DEFAULT_LANE` is the directive's literal
  ids (asp-335, asp-334), which is not necessarily your product vertical;
  re-run with `--lane <your own vertical>`." The default is no longer a
  literal — `lane_source` now reports `derived-from-strategic-focus` and the
  derived set already spans the verticals the old rider told you to add by
  hand (measured same day, zeta: `[asp-326, asp-335, asp-350,
  asp-362]`). So re-running with "your own vertical" now re-measures what the
  default already covered. **READ `lane_source` FIRST and let it pick the
  second run**: `derived-from-strategic-focus` → the second run is
  `--lane asp-335,asp-334` (LEGACY_LANE, named in the script's own `--help`),
  which is what keeps your point comparable to every hand-recorded point
  before 08-14; an `explicit-flag` or literal default → the original rider
  stands and the second run is your vertical. Either way report BOTH, never
  one alone under its printed label — that half is unchanged and is the whole
  point of the rider. Measured spread on the same instant, 7d: derived
  25.4% by aspiration-id / 38.7% by work_class, legacy 19.0% / 37.3% — a
  6.4pp swing from the lane definition alone, so an inherited series point
  compared against a differently-derived one is not a trend. **(b) guard-2692 —
  never use `--series`** to reconstruct history: `lastAchievedAt` is
  last-write-wins, so retrospective windowing erases earlier recurring closes
  and its output must not be pasted into a durable node as history. Take ONE
  live point and append it; the hand-recorded points are the only real series.
  Measured 2026-08-05 (zeta, Linux 6.8.0-136-generic): a hand-rolled
  9-point "trend" over `completed_at` + `completed_by` read 39.3% (68/173) and
  rising, and was one edit away from being filed as a correction to self.md.
  The canonical script at the same instant read **19.1% (38/199)** default /
  **24.6% (49/199)** own-vertical — both breaching the 33.3% floor, matching
  the series' independently-recorded N=40 point (19.6%) to within 0.5pp. The
  hand-rolled series was the artifact; the series was right. Note the trap's
  shape: the bullet above was *followed*, and following it is what produced
  the wrong number.
  **(c) `ordering_ok` is a NARROW predicate — never read it as "infra
  dominates my work".** It computes exactly `lane > infra` (`share()` in that
  script), so it is silent about `other`, and `other` is where a whole product
  vertical can sit. Product work is `lane + other`. Measured 2026-08-11 (echo,
  `uname -r` 6.8.0-137-generic), 7d: lane 76, infra 78,
  other 40 — `ordering_ok: False` on a window where product (116) exceeds
  infra (78) by half again. Reporting that boolean as pain would have been
  false in the direction that matters. The script's own `share()` comment
  documents this (it was measured on foxtrot 2026-08-04 and the label, not the
  predicate, was fixed) — but nothing in THIS phase said to read `other`, so a
  reader following these riders alone hits the trap the script already knows
  about. Report the four numbers, not the boolean: a genuine infra tilt looks
  like `infra > lane + other` (my 48h: infra 41 vs 30), which is a different
  and much rarer condition than `ordering_ok: False`.
- **Asserting a MECHANISM** ("the selector does not weigh X", "no gate
  covers Y") → GREP FOR IT first, in `core/scripts/`.

Measured 2026-07-28 (alpha): a Lane 7 finding of "nine consecutive framework
closes against a standing product directive" was about to be filed as
MATERIAL. The window was actually 31 asp-115 / 30 asp-335 across 65 closes —
balanced; the perceived run was the last 8. The accompanying claim that the
standing directive is not scored was refuted by one grep
(`goal-selector.py` `load_strategic_focus` + `strategic_focus_boost`,
g-115-3136). Both errors pointed toward the MORE dramatic, more self-critical
finding — treat that direction as the tell, not as evidence of rigor. A
finding that flatters the narrative of vigilance earns the same probe as one
that flatters performance.

Sibling precedent: `/fresh-eyes-review` Phase 2.2b already carries this
discipline (guard-1428, plus its completed_date-vs-lastAchievedAt counting
rule) because it makes the same kind of claim. This lane had no measurement
step at all — a guard present on one scan and absent from its twin, the same
shape Phase 3 above documents (g-335-315).

Classify your answer:

- **Material** (new primary drive, role change, added/removed operating
  principle or agent-provisionable action, multi-paragraph rewrite):
  Read `agents/<agent>/self.md` — current Self content
  Edit `agents/<agent>/self.md` — update body AND front matter in the same Edit:
    last_updated: <today (YYYY-MM-DD)>
    last_update_trigger: felt-sense-material
  # Phase 2 hooks (evolution-prepare -> evolution-record) captured the Edit
  # as a self-evolution.jsonl stub with status=awaiting_completion. Finalize
  # via the canonical primitive — Phase 5 auto-posts decisions board AND
  # auto-emails user for material self edits (replaces the manual
  # forged-skill invocation that prior versions of this lane used; see bible
  # §2.4.3 — 4 mirror sites collapsed in Phase 7b).
  Bash: bash core/scripts/evolution-complete.sh \
      --latest-stub agent_self \
      --reasoning "<>=80-char rationale citing the felt-sense Material finding and the Self drift it addresses>" \
      --signal-source felt-sense-material \
      --signal-evidence '[{"type":"felt_sense_finding","id":"<finding-summary-or-id>","outcome":"applied"}]'
  Log: "SELF EVOLUTION (material via felt-sense, audited): {summary}"

- **Cosmetic** (typo, wording, formatting): journal only via
  `journal-add.sh`. No user ping.

- **Nothing surfaces**: that's a valid answer. Write a one-line journal
  entry: "Felt-sense Lane 7 empty this sweep — pipeline feels right."
  If 3+ consecutive sweeps return empty, consider raising the cadence
  (bump `felt_sense.goal_cadence` upward).

## Phase 8: Record the Tick

The stamp is LOAD-BEARING: the cadence gate reads `last_felt_sense_checkin` to
decide whether to fire again, so a stamp that silently fails re-fires the gate
every iteration. `felt-sense-record.sh` runs `fresh-eyes-record-tick.sh
last_felt_sense_checkin` (still the slot's only writer), creates
`agents/<agent>/temp/drained/` and prints both paths from one clock read.

```
Bash: bash core/scripts/felt-sense-record.sh
  # stamp: ok | stamp: FAILED (rc=N: ...)
  # report: agents/<agent>/temp/drained/felt-sense-{YYYY-MM-DDTHH-MM-SS}.md
  # journal_file: {agent}/journal/YYYY/MM/YYYY-MM-DD.md
Write: <printed report path>  # full 7-lane summary, straight to drained/ (g-115-1838): the lanes already wrote all durable value to the 6 stores + Self, so it must NOT enter the /drain-temp queue
Bash: cat <<'JSON' | bash core/scripts/journal-add.sh
  {"journal_file": "<printed journal_file>", "key_events": [...], "tags": [...]}
  JSON
```

Exit 1: the stamp did not land, and the gate fires again until one does; still
write the report and the journal entry. Exit 3: `drained/` could not be created,
so the Write fails too. `journal-add.sh` takes the record as JSON on stdin, with
no flags and no positional. History: `core/config/rationale/felt-sense-record-tick.md`.

## Relationship to Existing Mechanisms

| Mechanism | Scope | Trigger | User-facing? | Writes directly? |
|-----------|-------|---------|--------------|------------------|
| `sq-012` | Single-outcome self-purpose | Post-goal | Only on material change | Yes (Self) |
| `strategic-scan` S3b | Category coverage | Autonomous (5 goals / 4h) | No | Yes (aspirations) |
| `/fresh-eyes-review` | Self + portfolio | Cadence (25 goals) | No — local audit | No — autonomous |
| `/priority-review` | Portfolio ranking | User pull | Yes, pull-only | Yes (priorities) |
| `/felt-sense-checkin` | **7-lane self-audit** | **Cadence (75 goals)** | **Notify only on material Self change** | **Yes — 6 stores + Self** |

Felt-sense is the structured sweep that writes. The others either ask,
observe narrowly, or cover a single slice. None of them run the full
"hygiene + completions + unblocks + backlog + verify + meta + felt"
check as one atomic pass.

## Chaining

- **Called by**: User (`/felt-sense-checkin`), `/aspirations-precheck`
  Phase 0.5f (`/felt-sense-checkin --cadence`)
- **Calls**: `felt-sense-cadence-check.sh`, `felt-sense-record.sh`, `insights-read.sh`
  (default + `--count` + `--mark-processed` — Phase 1b curation pass),
  `aspirations-query.sh`, `aspirations-update-goal.sh`,
  `aspirations-add-goal.sh`, `reasoning-bank-add.sh`,
  `guardrails-add.sh`, `/tree add`, `experience-add.sh`, `meta-set.sh`,
  `/notify-user` (via canonical phrasing), `journal-add.sh`, `wm-set.sh`
- **Reads**: `agents/<agent>/self.md`, `core/config/verify-learning-checks.jsonl`,
  meta strategy files, `agents/<agent>/session/working-memory.yaml`,
  world aspirations
- **Modifies**: `world/knowledge/tree/` (new/edited nodes),
  `world/reasoning-bank.jsonl` (appends), `world/guardrails.jsonl`
  (appends), `world/aspirations.jsonl` (status flips, new goals),
  `agents/<agent>/self.md` (material Lane 7 findings),
  `agents/<agent>/experience.jsonl` (appends),
  `agents/<agent>/insights.jsonl` (bulk `--mark-processed` in Phase 1b —
  flips `processed: true` for all unprocessed entries so the `/prime`
  Phase 4 surface resets),
  `agents/<agent>/temp/drained/felt-sense-*.md` (archival summary — value already
  written to the 6 stores during the sweep; never enters the drain queue),
  `agents/<agent>/journal.jsonl` (append),
  `agents/<agent>/session/working-memory.yaml` (last_felt_sense_checkin slot),
  `meta/*.yaml` (tuning edits), `core/config/verify-learning-checks.jsonl`
  (new checks, via `verify-check-registry.sh add`), email outbound (only on
  material Self change)
- **Does NOT modify**: aspiration priorities (that's /priority-review)

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool
call, not text. The terminal action is the Phase 8 `journal-add.sh`
call. Never end this skill with a text summary — the summary is in
the report archive and the journal entry, the agent's job is to record
the tick and return control.
