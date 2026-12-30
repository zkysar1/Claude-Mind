# Rationale: Felt-sense Phase 2's query-reading method, Phase 5b's `--all-skills` and the Multi-Agent Safety Rule's history

Referenced from `.claude/skills/felt-sense-checkin/SKILL.md` Phase 2 (after the `--full`
paragraph) and Phase 5b (after the staleness-scanner call). Since LLM-reduction item 504 the
skill keeps only the instruction sentences of the two blocks below: in Phase 2, that both queries
carry signal and how to read a zero from the first, where new readings go, the seven method rules'
headings and imperatives, the `outcome_note` discriminator, the field-presence probe, the
attribution fields and consequence (c); in Phase 5b, the `--all-skills` rule and its
read-the-sub-population-counts sentence. Both blocks are kept here whole, verbatim from the skill
as of that move (main at 8cc44e0f76), so the measurements and derivations behind each rule stay
findable. The dated readings themselves stay in `world/readings/felt-sense-readings.md`.

LLM-reduction item 573 (2026-12-27) added two more blocks, word for word: Phase 5b's closing note on
the paths and checks the scanner exempts (appended to § Phase 5b below), and the skill's
Relationship to Existing Mechanisms section (the last section here). The skill keeps a pointer
line to the second in its Chaining list.

## Phase 2: reading the two queries

Note (2026-12-25, item 504): the mechanism in the first paragraph below has changed since it was
written. `aspirations-loop-digest.md` Phase 4 no longer issues a separate
`aspirations-update-goal.sh status in-progress` after the claim: `aspirations-claim.sh --start`
writes `status in-progress` in the claim's own store write (g-374-495), and a claim on a
partner's queue never starts the goal (rb-3673). The conclusion stands (`in-progress` is
occupied in the ordinary configuration), but a zero from it can no longer be read as the window
between a claim and a second call.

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

## Phase 5b: why --all-skills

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

The paragraph that closed the skill's Phase 5b, moved word for word by item 573.
`verify-learning-staleness.py` applies both exemptions itself (its external-path note and
`is_negative_assertion`), so the sweep has nothing to do with them:

Note: meta/ and world/ paths are excluded from L1 by design — they
live at user-supplied external paths per `agents/<agent>/local-paths.conf`
and would always fail a local-repo existence check. Negative-
assertion checks ("MUST NOT exist", "test ! -f", "Phase X absent")
are also exempt — those verify correct removal of artifacts.

## Multi-Agent Safety Rule: why the name alone is not ownership, the g-115-683 origin and the sibling-scan audit

Moved verbatim from the skill's Phase 2 Multi-Agent Safety Rule by LLM-reduction item 523 (main at
be739d395d): rule 1's measured reason, the Origin note under the Phase 2 call, and the Sibling
Scans Note's audit table. The skill keeps rule 1 itself, a pointer line in each place, the
Sibling Scans Note heading and its rule for new scan-then-mutate patterns.

   **Why the name alone is not ownership (g-115-5147, measured).** Under the
   Mind/Body split one agent runs several SESSIONS, so `claimed_by ==
   $MIND_AGENT` is true for a LIVE peer instance of yourself, and the name
   test reads that as "mine, safe to mutate". The same 32 records were counted
   from two sessions minutes apart: the reducer saw foreign=13/13, the holding
   worker Body saw foreign=0/17. **Identical records, opposite verdict, decided
   only by which session is asking** — which is exactly why the name test
   FEELS safe: from inside the holding session it is correct on every row, and
   it is wrong on every row from anywhere else.

**Origin**: g-115-683 incident (2026-05-13, zeta iter 6 session 28). Felt-sense
Phase 2 read `status=in-progress` mid-sequence on a goal alpha was completing
(claimed at 03:25:51, completion sequence 03:32-03:36). Reset to pending at
03:33:07 — racing with alpha's completion writes. Alpha had to re-execute
close (3 extra writes at 03:36:00-10). Worse race window: if alpha's NEXT
iteration claimed `status=pending` before alpha's in-flight re-detection,
double-execution. See `zeta/experience/exp-g-115-685-investigate-rogue-status-flip.md`
and `.claude/rules/check-team-state-before-silent.md`.

Audited 2026-05-13 (g-115-687) for the same "scan in-progress goals →
mutate status" pattern class:

| Skill | Pattern present? | Notes |
|-------|------------------|-------|
| `/aspirations-verify` | No | Mutates status only on goal it just verified (Q1/Q2/Q3 paths operate on the in-flight goal, not orphan scans) |
| `/aspirations-state-update` | No | Phase 8.5 reads narrative/findings, no in-progress scan |
| `/aspirations-learning-gate` | No | Phase 9.5 audits retrieval-session.json, no goal mutation |
| `/agent-completion-report` | No | Read-only report skill |
| `/reflect-maintain` | Yes (fixed) | Scans `pending|blocked` goals (not `in-progress`), mutates via COMPLETE/SKIP/SCOPE-DOWN/UNBLOCK. Distinct race surface — a partner claiming a pending goal mid-grooming could race the COMPLETE write. Step 3 now has the same claimed_by guard pattern as Phase 2 here (g-115-689 close, 2026-05-13). |

## Relationship to Existing Mechanisms (felt-sense)

Moved word for word from the skill's section of the same name by item 573 (main at db8e0ead0f).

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
