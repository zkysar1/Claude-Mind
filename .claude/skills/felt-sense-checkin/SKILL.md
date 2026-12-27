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
(guard-2467). Do NOT "fix" this by deleting the first query. Read its zero as
"no worker Bodies active", never as "no out-of-cycle work found" — the
guard-1715 class, where a scan with an empty population reports clean
identically to one that examined everything.

> **The dated readings that used to live here — every box, kernel, count,
> composition and tally, verbatim — moved to
> `world/readings/felt-sense-readings.md` on 2026-08-19 (g-115-5766).**
> Read the ledger when you are checking whether a reading is stale, tracing how a
> rule below was derived, or adding a reading. **Append new readings THERE, never
> here** — this block asked for exactly that while offering nowhere else to put
> one, which is why forty-one arrived anyway.
>
> **1. THE COUNT IS A STOCK, NEVER A FLOW — so no delta between two readings is
> a rate.** Record your instant beside your count.
>
> **2. THE VANTAGE DECIDES WHICH COLUMN CARRIES THE PROTECTION.** Check whose
> name fills `claimed_by` before deciding which counter means anything.
>
> **3. AN IDENTICAL COUNT IS NOT A STILL QUEUE — DIFF THE COMPOSITION.** An
> "identical" reading bounds the NET at zero and says nothing about the flow.
>
> **4. PROBE CLAIMANT LIVENESS BEFORE A BIG NUMBER BECOMES A CONCLUSION ABOUT A
> PARTNER.** `liveness-check.sh --agent <claimant>` in the same breath as the
> count. Record the age, not just the verdict.
>
> **5. DO NOT READ THE AGGREGATE ALONE — THERE ARE TWO COMPARTMENTS**
> (guard-4128). A small total can be a drained first compartment sitting beside a
> replenishing second one, and reading the sum inverted the verdict once already.
>
> **6. A SMALL MUTABLE COUNT IS THE GATES WORKING, NEVER A SMALL POPULATION.** Do
> not read the ownership gates' correct refusal as an empty queue.
>
> **7. RECORD `hostname` AND `uname -r` VERBATIM, NEVER A NICKNAME.**

On a fleet running worker Bodies, a worker finishes a goal and DELIBERATELY
leaves it at `in-progress` for its reducer Mind to close. **(a) The
discriminator is `outcome_note`, not claim age** — age looks like staleness
under both readings, and reading 64h as abandonment is how a false "the
partner's close path is broken" goal gets filed (nearly filed here, one probe
short). Probe field presence across STATUSES, not within one, before calling
anything schema-absent. The fields that do carry worker/reducer attribution here
are `completed_by` / `executed_by` and their `_sid` twins; `completed_date` is a
partial legacy twin of `completed_at` (3628/4193) and is not a substitute for
it. **(c) `claimed_by is null` does NOT make a worker-delivered goal free to
close.** Read `executed_by` and the `outcome_note` before the null claim
persuades you.

The measurements and derivations behind these rules, verbatim:
`core/config/rationale/felt-sense-phase2-readings.md`.

### Multi-Agent Safety Rule (MANDATORY)

In a multi-agent world, `status=in-progress without my claim` is OFTEN
partner work mid-execution, NOT orphan state. Before any mutation:

1. **Read `claimed_by` AND `claimed_by_sid` first. Ownership is the
   CONJUNCTION, not the name.** Mutate only when
   `claimed_by == $MIND_AGENT` **AND** `claimed_by_sid == $MIND_SID`.
   If `claimed_by` is set AND `claimed_by != $MIND_AGENT`, the goal is
   partner work — SKIP it. Do NOT reset to pending. Do NOT mark completed.

   Why the name alone is not ownership (g-115-5147, measured):
   `core/config/rationale/felt-sense-phase2-readings.md` § Multi-Agent Safety Rule.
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

**Origin**: the g-115-683 partner race (2026-05-13):
`core/config/rationale/felt-sense-phase2-readings.md` § Multi-Agent Safety Rule.

### Sibling Scans Note

The 2026-05-13 audit of sibling skills for the same pattern (g-115-687):
`core/config/rationale/felt-sense-phase2-readings.md` § Multi-Agent Safety Rule.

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

The g-250-03-c case (2026-07-29) this step exists for:
`core/config/rationale/felt-sense-block-signal-gates.md` § Step 3.0 and Gate 1.

### Gate 1 — Phase 2's Multi-Agent Safety Rule applies here too

This phase mutates goal status exactly as Phase 2 does, so the same guard
applies. `felt-sense-ownership.sh --phase 3` applies every clause below, plus
Phase 2's name-less-sid and chat-goal holds, to every row before you see it, and
its tests pin each clause. The clauses stay **written out here rather than
inherited by reference**: a guard carried by REFERENCE is precisely the shape
that keeps going missing in this file (g-115-5147, 2026-08-07; the g-335-315
origin: `core/config/rationale/felt-sense-block-signal-gates.md` § Step 3.0 and
Gate 1). Since 2026-12-18 both phases call the same script, so the predicate
itself can no longer be present in one phase and absent in its twin. The clauses:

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

**`--all-skills`, not the default.** Same vacuous-population class as rb-245 /
guard-645: read the sub-population counts, not just `stale_count`. Why the
default misses a lane, and the 2026-07-31 measurement:
`core/config/rationale/felt-sense-phase2-readings.md` § Phase 5b: why --all-skills.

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
  Before reporting that number, Read `core/config/felt-sense-directive-lane.md`
  and follow its three riders: run it twice (guard-1944; read `lane_source`
  first, it picks the second run, and report both runs), never with `--series`
  (guard-2692), and report lane, infra and other (product work is lane +
  other), never the `ordering_ok` boolean.
- **Asserting a MECHANISM** ("the selector does not weigh X", "no gate
  covers Y") → GREP FOR IT first, in `core/scripts/`.

The 2026-07-28 alpha incident behind these bullets, and the sibling precedent,
are in `core/config/felt-sense-directive-lane.md`. Both errors pointed toward
the MORE dramatic, more self-critical finding — treat that direction as the
tell, not as evidence of rigor. A finding that flatters the narrative of
vigilance earns the same probe as one that flatters performance.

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
