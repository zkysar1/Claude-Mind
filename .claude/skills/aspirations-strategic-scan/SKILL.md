---
name: aspirations-strategic-scan
description: "Performs a strategic environmental scan: reads world signals, recurring-goal outputs (infra health, email, audit trails), knowledge-tree frontier, portfolio health, and intrinsic motivation — then generates new aspirations from external observation rather than introspection. Use whenever the aspirations loop hits the strategic-scan cadence (every N iterations), the goal pipeline looks thin, or the orchestrator needs fresh work driven by real-world signal instead of self-generated ideas."
user-invocable: false
parent-skill: aspirations
conventions: [aspirations, goal-schemas, tree-retrieval, infrastructure]
minimum_mode: autonomous
execution_history:
  total_invocations: 0
  outcome_tracking:
    successful: 0
    unsuccessful: 0
    success_rate: 0.0
  last_invocation: null
revision_id: "skill-bootstrap-aspirations-strategic-scan-f6bdae"
previous_revision_id: null
---

# /aspirations-strategic-scan -- Strategic Environmental Scan

Periodically "step back and look at the world." Unlike sparks (reactive to one goal)
or evolution (watching agent learning curves), this skill reads the ENVIRONMENT --
recurring goal outputs, knowledge freshness, portfolio balance, and unexplored territory
-- and generates work from what it observes.

**Design principle**: Sparks ask "what did I just learn?" Evolution asks "how am I growing?"
Strategic scan asks "what does the world need?" This is the intrinsic motivation engine.

## Inputs

- `scan_trigger`: Why the scan was triggered ("goal_cadence", "recurring_settling", "time_cadence")
- `source`: Source identifier for goal/aspiration creation

## Step 0: Load Conventions

`Bash: load-conventions.sh` with each name from the `conventions:` front matter.
Read only the paths returned (files not yet in context). If output is empty, proceed.

## Step 0.5: World-Scoped Phases Come From The Fleet Snapshot (g-115-10714)

S2a, S2b, S3 (axes 1/1b/2, S3c), S4a and S4b read WORLD stores; every agent's pass reproduced one
answer (16 ledger rows on 2026-10-25, 14 on 10-26). ONE call replaces those analyzers:

```
Bash: bash core/scripts/strategic-scan-world.sh ensure     # do not pipe it
IF rc == 0:   # REUSED or COMPUTED; its controls already ran
    S2a, S2b, S3, S4a, S4b are DONE: do NOT re-run their bodies. Add its `signals`; write the
    `portfolio_health_signal` slot, with that line's figures, if its S3c line says WRITE. COMPUTED ("LEDGER OWNER: yes")
    appends its LEDGER BLOCK and runs the S2a attach/stop-condition; REUSED appends the LEDGER LINE.
ELSE:         # rc 2 = a control failed or an input was unreadable (nothing published); rc 3 = setup
    Read core/config/strategic-scan-world-fallback.md and run those phase bodies by hand; say in
    the ledger row that the snapshot was unavailable. A pass that gets rc 0 never reads that file.
```

Append each as printed, under its dated heading: a block opened any other way, such as a bare `- `
bullet, is refused by the readings-ledger merge handler when a peer appends concurrently (guard-7877).

STILL PER-AGENT every scan: S1, S3b, S4.5, S4.6, S5 including the `last_strategic_scan` stamp. The
snapshot never gates the stamp (guard-2585) and expires with `strategic_scan.hours_cadence`. Why:
`core/config/rationale/strategic-scan-world-snapshot.md`.

## Phase S1: Recurring Goal Output Review

Read recent execution history for each recurring goal. Recurring goals are the agent's
"sensors" -- they periodically observe the world and produce data. This phase reads
that data and looks for signals that demand new work.

```
# ⛔ ALREADY OWNED — DO NOT RE-FILE. The header used to read "KNOWN-INERT"; that
# is FALSIFIED as of 2026-08-16 — the `achievedCount` gate is LIVE (echo;
# both files in one call: summary 36 of 220 carry the key and 34 clear `>= 2`, so
# S1 selects ~34 sensors/scan; the full compact carries 92/74). The prior
# 0-of-2437 reading (zeta, 2026-08-12) was real and is SUPERSEDED; when and
# why the field appeared is unmeasured — do not assert a cause. A recurrence now
# announces itself via the zero-guard below rather than printing as health.
#
# ⚠ THE GATE GOING LIVE MADE THIS PHASE MORE DANGEROUS, NOT LESS — a silent
# no-op became a confidently-stale detector, and the second owner below is now
# the binding defect. S1 reads only the BOUND AGENT's experience file, and world
# sensors are run by whichever agent picks them up. Measured the same run on
# `g-335-09` (the live customer-spend monitor — a revenue sensor): this box held
# **7 of 30** records fleet-wide (23%), newest local **2026-08-02** against fleet
# newest **2026-08-16** on zeta. Read locally, S1 would have reported "30th
# consecutive zero-live run" as a current finding while the fleet was at run 48+,
# and zeta's two newest records are titled `refusing-a-zero-from-the-wrong-channel`
# and `dark-envs-keep-billing` — i.e. that zero had already been refused.
# BEFORE REPORTING ANY S1 TREND: count the sensor's records across ALL agent
# stores (`experience-read.sh --goal <id>` per agent via MIND_AGENT; raw
# parse is hook-refused) and compare the newest fleet-wide timestamp to your
# newest local one. A local-only read is a claim about this box.
# ⚠ THAT COMPARISON CANNOT RUN ON THE WORST CASE: `mine == 0` yields no local
# timestamp, and `len(entries) < 2 -> continue` drops the sensor BEFORE any
# detector — no signal, no warning, no count, so "healthy" and "invisible to this
# box" print identically (guard-1715). Measured 2026-08-19 (alpha,
# 6.8.0-137-generic), top-10 sensors / 6 stores: 10/10 cross-agent, 9/10 local <
# fleet; `g-353-03` read **mine 0 of 12** (bravo holds all 12), `g-115-151`
# (production health, ach=140) mine 1/5 with local newest 26d behind fleet. The
# only mine==fleet row was alpha-private by construction. SO: report the
# `mine/fleet` census per sensor and name `mine < 2` rows DROPPED. Owned by
# g-115-3215 — file nothing.
#
# OPEN OWNERS (re-verify before acting): **g-115-3215** — the cross-agent
# blindness, now the LIVE one; g-115-5318 (8 of 10 recurring goals have <2
# experience records; COMPLETED 2026-11-23). g-115-3246 CLOSED 2026-08-21: its S1 premise expired with
# the FALSIFIED line above, and it shipped the zero-guard below.
#
# This marker exists because the ritual honestly recomputes S1 every scan, so with
# nothing here saying the finding is known, each pass re-derives it as new — the
# guard-1984 shape (a guardrail cannot outvote the instrument it guards), so the
# note belongs in the INSTRUMENT, not in another goal (rb-7613). A suppression
# marker with no re-examination path makes the first suppression the last one
# forever (tree node `detector-dedup-lease-without-release`); the FALSIFIED line
# above is that release — RE-MEASURE, do not inherit.
#
# The old `lastAchievedAt is not None` substitute is NO LONGER NEEDED (it was a
# workaround for the absent field). Run the gate as written. Do NOT file a goal
# about the gate itself.
Bash: load-aspirations-compact.sh -> IF path returned: Read it
recurring_goals = [g for asp in compact for g in asp.goals
                   if g.get("recurring", False) and g.get("achievedCount", 0) >= 2]
# REGRESSION GUARD (g-115-3246), symmetric with S2's below: the fleet HAS recurring
# sensors, so a 0 here means the projection lacks `achievedCount`, NOT that the
# fleet is quiet. A detector whose broken state renders identically to its healthy
# state is invisible -- that asymmetry is why S2a was caught and S1 was not.
recurring_total = sum(1 for asp in compact for g in asp.goals if g.get("recurring", False))
IF len(recurring_goals) == 0:
    Output: ">> WARN strategic-scan S1: 0 sensors from {recurring_total} recurring goals -- projection likely lacks `achievedCount` (g-115-3246). Check WHICH file load-aspirations-compact.sh returned before trusting 'no recurring-sensor signals': the full compact carries the field, the summary does not."

signals = []
# "Most-recently-achieved" ranks by lastAchievedAt, EXCEPT a goal whose lastAchievedAt equals
# its last_shelved_at: that stamp is a SHELVE, not an achievement (g-115-7126), so rank it by
# its previous achievement or last, never as freshly achieved.
FOR EACH rg in recurring_goals (cap at 10 most-recently-achieved, shelve stamps not counted):
    # Read last 3 experience entries for this recurring goal
    Bash: experience-read.sh --goal {rg.id}
    entries = parse result

    IF entries is empty or len(entries) < 2: continue  # need 2+ for trend

    # S1a: Regression detection
    # Are metrics, health indicators, or quality measures getting WORSE
    # across recent entries? The LLM interprets the experience text --
    # this is domain-agnostic because any recurring goal's output works.
    # Look for: error counts increasing, success rates decreasing,
    # response times increasing, data quality declining, scores dropping.
    IF entries show worsening trend across 2+ consecutive executions:
        signals.append({
            type: "regression",
            source_goal: rg.id,
            aspiration: rg.parent_asp_id,
            description: "Recurring goal '{rg.title}' shows worsening trend: {what_is_declining}",
            severity: "HIGH",
            evidence: [concise entry summaries]
        })

    # S1b: Anomaly detection
    # Did the most recent execution produce results significantly
    # different from the prior pattern? Not necessarily worse -- just different.
    # Anomalies are worth investigating because they signal change.
    IF latest entry is significantly different from prior entries:
        signals.append({
            type: "anomaly",
            source_goal: rg.id,
            aspiration: rg.parent_asp_id,
            description: "Anomaly in '{rg.title}': {what_changed}",
            severity: "MEDIUM",
            evidence: [concise entry summaries]
        })

    # S1c: Stagnation detection
    # Has this recurring goal produced identical/near-identical results
    # for 3+ consecutive executions? If so, the monitoring may need to
    # look at something different, or the thing being monitored is stuck.
    IF all entries are semantically identical for 3+ executions:
        signals.append({
            type: "stagnation",
            source_goal: rg.id,
            aspiration: rg.parent_asp_id,
            description: "Recurring goal '{rg.title}' producing identical results for {N} executions -- monitoring may need to evolve or the subject is stuck",
            severity: "LOW",
            evidence: [latest entry summary]
        })
```

## Phase S2: Knowledge Frontier Scan

> S2a and S2b come from Step 0.5. Their by-hand bodies are in
> `core/config/strategic-scan-world-fallback.md`, read only when `ensure` fails. The attach
> step below is not in the snapshot: run it on a COMPUTED pass and after a by-hand S2a.

```
# ⛔ THIS SIGNAL IS ALREADY OWNED FIVE TIMES OVER — DO NOT FILE A SIXTH GOAL.
# Measured 2026-08-13 (foxtrot, hostname laptop-host, uname -r
# 6.6.87.2-microsoft-standard-WSL2): an owner search on this exact signal returns
# **5 goals**, all `asp-115`, all MEDIUM — g-115-3309 (skipped), g-115-3816
# (skipped), and **g-115-4132 / g-115-5198 / g-115-5462 still PENDING**. Their
# titles carry the counts each scan happened to measure ("8 stale", "9 stale",
# "9 stale (30d+)"), which is the tell: this is one recurring signal re-filed
# under a fresh number every few passes, not five findings.
#
# This is the SAME shape S1 and S4a carry markers for, and the reason it kept
# recurring is that S2a did not: the ritual honestly recomputes the count every
# scan, and with nothing here saying it is known, each pass re-derives it as new
# (rb-7613; guard-1984 — a guardrail cannot outvote the instrument it guards, so
# the note belongs in the INSTRUMENT). S4a's marker cited g-115-4840, now CLOSED SKIPPED
# (read 2026-11-23): filing here still makes this block the second detector needing
# that consolidation.
#
# WHAT TO DO INSTEAD: report the split below as an observation, and if your
# measurement differs materially from the pending owners' stated counts, ATTACH
# it to the NEWEST pending owner (g-115-5198) rather than opening a new goal —
# their numbers are stale by construction (rb-5818), and a fresh count is worth
# more to whoever executes them than a sixth queue entry. Route nothing to S5.
#
# ⛔ STOP CONDITION ON THE ATTACH — READ THE NOTE BEFORE APPENDING TO IT.
# "Differs materially" is satisfiable on nearly every pass, so gate on TOKEN
# PRESENCE, not judgment: grep the note for YOUR OWN tokens — the numerator
# (`STRUCTURAL: N`), each member key, your `hostname`. ALL present = this is a
# REPRODUCTION, not news: APPEND NOTHING, and route one row to
# `world/readings/strategic-scan-readings.md` (where this phase already sends every
# other reading) instead. Append ONLY a NEW member key, a numerator that moved,
# or a falsified prior — never a histogram that advanced one day per calendar day.
# Rationale (WHY mechanical + the 13-append measurement behind it):
# core/config/rationale/s2a-attach-stop-condition.md
#
# AND READ THE SPLIT, NOT THE RAW COUNT, BEFORE JUDGING SEVERITY: the re-verify
# cohort is content DELIBERATELY re-verified, so those dates are the most
# trustworthy in the list, not the least (see the rise-reading paragraph in the
# fallback file's S2a).
# 2026-08-13: 26 raw / 8 re-verify / 18 suspect — a raw-26 signal overstates the
# real frontier drift by ~44%.
```

## Phase S3: Aspiration Portfolio Health

> Axes 1/1b/2 and S3c's figures come from Step 0.5. Their by-hand bodies are in
> `core/config/strategic-scan-world-fallback.md`, read only when `ensure` fails. S3b stays
> yours every scan, and S3c's write runs when Step 0.5's S3c line says WRITE, taking `high_pct`
> and `completed_unarchived` from that line. The S3c body below is the by-hand path: its
> `active_asps` is defined only in the fallback file's axes body.

```
# S3b: Self priority coverage
# Check if Self's stated priorities have corresponding active work.
Read agents/<agent>/self.md
Extract the key responsibilities/priorities from Self
Compare against active aspiration titles and goal categories.
uncovered = [priority for priority in self_priorities
             if no active aspiration or goal addresses it]

IF uncovered:
    signals.append({
        type: "uncovered_priorities",
        description: "{len(uncovered)} Self priorities without active work: {uncovered[:3]}",
        severity: "MEDIUM",
        priorities: uncovered[:5]
    })

# S3c: Portfolio health signal (consumed by evolve Step 2.75)
# Lightweight detection — evolve does the actual cleanup.
high_count = sum(1 for a in active_asps if a.priority == "HIGH")
high_pct = high_count / len(active_asps) if active_asps else 0

completed_unarchived = sum(1 for a in active_asps
    if all(g.status in ("completed","skipped","expired") for g in a.goals if not g.get("recurring"))
    and any(g for g in a.goals if not g.get("recurring")))

IF high_pct > 0.70 OR completed_unarchived >= 2:
    echo '{"priority_inflation":<true if high_pct exceeds 0.70>, "high_pct":<high_pct>, "completed_unarchived":<completed_unarchived>, "detected_at":"<now>"}' | wm-set.sh portfolio_health_signal
```

## Phase S4: Curiosity and Novelty Seeking (Intrinsic Motivation)

> S4a and S4b come from Step 0.5. Their by-hand bodies are in
> `core/config/strategic-scan-world-fallback.md`, read only when `ensure` fails.

## Phase S4.5: Silent-Gap / Orphaned-Asset Audit (g-318-11)

Systematizes the g-318-08 manual audit. Runs four detectors -- (a)
written-never-read stores, (b) stale telemetry/probes, (c) zero-input
mechanisms, (d) never-invoked skills -- behind the two LOAD-BEARING suppression
gates the manual run proved are the whole point: the **rb-245 zero-count
verification gate** (verify a field-name / grep-pattern / content-timestamp
against a live record before concluding "orphaned") and **dedup-against-open-
goals** (skip any gap already tracked by an open goal's title/description/
origin_signal). Only genuinely-NEW, verified gaps are filed as Investigate
goals. The COMMON CASE IS 0 NEW GAPS (per g-318-08, every gap is usually already
tracked or resolved) -- the audit's value is the TAIL: catching the NEXT gap
early, before it festers 24 days like ohs-trend did.

This belongs HERE (the strategic-scan step-back point, ~5-goal/4h cadence) and
NOT in a high-frequency precheck sweep: low cadence + strict dedup + rb-245
keep signal/noise high. The audit self-files via `--apply` (its own dedup +
rb-245 are the gate spurious/duplicate finds never pass), so its gaps do NOT
also feed the S5 `signals` list -- that would double-file.

```
# Direct py -3 (NOT a bash wrapper) per rb-225/rb-247 (Windows bash-subprocess
# hang). --apply files verified-NEW gaps into asp-115; dedup keeps re-filing idempotent.
Bash: py -3 core/scripts/silent-gap-audit.py --apply --output json
Parse the JSON result.
Output: ">> Silent-gap audit: {new_gap_count} NEW filed | {len(suppressed_dedup)} dedup-suppressed | {len(suppressed_rb245)} rb-245-suppressed"
FOR EACH g in new_gaps[:5]:
    Output: "  NEW [{g.detector}] {g.target}: {g.summary[:80]}"
FOR EACH f in filed:
    Output: "  filed {f.goal_id} ({f.detector}:{f.target})"
# Fail-open: any audit error (daemon read failure exits 1 by guard-383, a
# detector exception, a filing timeout) is logged and the scan CONTINUES to S5.
# The audit must never block the strategic scan. A filing that times out but
# lands is self-corrected by next-cadence dedup (idempotent).
```

## Phase S4.6: Skill-Reconsolidation Cadence (g-355-07)

Turns the g-355-06 invocation->outcome join into ACTION on the SAME
strategic-scan cadence as S4.5. `skill-evaluate reconsolidation` ranks skills by
`failure_rate x (1 - quality_overall)` from the skill-attribution ledger;
`--apply` routes each candidate at/above the threshold into ONE advisory
Investigate goal (evidence = recent_failing_goals), deduped by EXACT
origin_signal (`investigate:skill-reconsolidation-<skill-slug>`) against every
open goal AND every such goal CLOSED within 14d (rb-3523), so re-filing is
idempotent across cadences (g-115-2196 exact-key dedup, never a title
substring). Bounded since g-115-4215 (`--apply` restored 2026-10-04): >=2 DISTINCT
failing goals per candidate, at most `--max-file` (default 1) filings per run, and
NOTHING filed (`apply_refused`) when the goal store was unreadable. The filed goal asks the agent to REVIEW the
failing skill's SKILL.md against its failures and refine the pseudocode — it
NEVER auto-modifies the skill (advisory-refine constraint). Belongs HERE (not a
high-frequency sweep) for the SAME reason as S4.5: low cadence + exact-signal
dedup keep signal/noise high. Common case is 0 candidates (a healthy fleet has
no skill failing >= min_failures) — the value is the TAIL: catching a regressing
skill early, before its failures compound.

Direct py -3 (NOT a bash wrapper): skill-evaluate reconsolidation is .py-only
(the daemon-routed .sh + endpoint expose read/report/underperforming/score, not
reconsolidation), and rb-225/rb-247 warn off the Windows bash-subprocess hang.
`--apply` files via the SAME daemon add-goal endpoint S4.5 uses, so world writes
route to the authoritative store (no tmp-collision — this is production, not a
test; guard-955 N/A).

✅ **g-115-4215 (2026-10-04): THE COMMAND NOW ENFORCES THE DISCRIMINATORS THIS MARKER
BUILT BY HAND — earlier-dated claims below describe the OLD command; this paragraph wins
any conflict.** Every run, 0 candidates included, emits `diary_coverage` (read
`classified_invocations` BESIDE `classifiable_ceiling`: the ceiling is NOT an upper bound)
and `goal_status_check` (`windows_cleared`, `failure_windows_status_unknown`,
`read_errors`). A candidate needs failures behind >=2 DISTINCT goals
(`distinct_failing_goals`). The join clears a never-closed window whose goal the store says
`completed`/`decomposed` (census-evicted ids included) and opens windows only on
`phase_start`/`phase_end`/`scorer_override` rows keyed by a real `g-N-N` (no
`precheck`/`none` tokens, no rows about another goal). NOT cleared: members whose status is
`pending` or `skipped` (sweep-closed goals) — resolve those by hand as below. A nonzero
`failure_windows_status_unknown` means the store could not vouch for some failures. Before/
after (5 agents): 2 candidates, all failures behind `g-335-816` -> 0 (`windows_cleared` 3).

⛔ READ THE `recent_failing_goals` DISTRIBUTION BEFORE BELIEVING ANY `failure_rate`
HERE — MEASURED 2026-08-12 (bravo, `uname -r` 6.8.0-137-generic),
21 candidates, **131 failure attributions, and exactly ONE distinct failing
goal_id behind all of them** (`g-335-816`). So every rate on that run answered
"was this skill invoked during g-335-816's window?", not "does this skill fail".
`fresh-eyes-tree` read 1.0 off a single invocation; `aspirations-strategic-scan`
flagged **itself** at 0.40 for having run during that window.

THE MECHANISM, and it was a default rather than a bug in the join: `g-335-816` is
`status: completed` in the authoritative goal store (closed 2026-08-05), but
`_resolve_window_outcome` did not consult that store until g-115-4215 (2026-10-04) —
it read journal outcomes plus `phase-12-productivity` closes from the execution-diary,
and its final line is still `return 'failure'` for a goal the store does not say
completed. A window with no *locally readable* success evidence was classified FAILED,
not `unknown`. The diary is a per-agent read-through cache (g-115-4143), so one
peer-closed goal whose evidence never landed on this box turned every skill invoked
in its window into a reconsolidation candidate. Absence of evidence was scored as
evidence of failure.

HOW TO TELL IN ONE LINE, before acting on any candidate:
`{g for c in candidates for g in c.recent_failing_goals}` — PRINT THE SET, do not
just take its `len()`. If it is 1 (or small relative to the candidate count), you
are reading a window confound. Cross-check the goal's real status with
`aspirations-read.sh` before treating it as a failure; `status: completed` there
settles it.

⚠ READ THE MEMBERS, NOT THE COUNT — the count alone can conceal the confound it
was written to expose. Measured 2026-08-14 (bravo, `uname -r`
6.8.0-137-generic): 21 candidates, and this expression returned **2** —
`{'g-335-816', 'precheck'}`. Against "if that is 1 (or small)", a 2 reads as
having cleared the check. It has not: `precheck` is not a goal id at all, so the
real goal denominator is still the SAME single completed goal, and the 21
candidates were byte-identical to the 2026-08-12 run above (`fresh-eyes-tree` 1.0,
`aspirations-verify` / `agent-completion-report` / `tree` 0.5, each citing
`g-335-816` only). A non-goal-id token entering this field means the window join
is keying on something other than goals for at least some rows — which widens the
confound rather than diluting it.
That replaced the "small relative to the candidate count" phrasing, which is an
undefined adjective a reader satisfies by inspection (rb-4173) and which a value
of 2 quietly passes. Dedup still suppressed all 21, so nothing spurious reached
the queue on that run either.

⚠ AND THE "REAL GOAL IDS" TEST WAS ITSELF DEFEATED THE SAME DAY — measured
2026-08-14T16:2x (bravo, `uname -r` 6.8.0-137-generic), 21
candidates: the set returned **4 members, all 4 matching `g-\d+-\d+`, 0 non-goal
tokens**, so the test one paragraph up PASSES CLEANLY on this run. Resolving all
four against the store: `g-335-816` completed (archived out of the active
record), `g-326-226` **completed** 2026-08-14, `g-115-6036` **pending**,
`g-326-225` **pending**. **ZERO of the four is a failure.** The join widening
from 1 member to 4 did not dilute the confound — it manufactured three more false
members, two of them PENDING, and a pending goal has no outcome to fail. That is
the unambiguous tell. (Top-5 rates were unchanged and still cite `g-335-816`
alone: `fresh-eyes-tree` 1.0, `aspirations-verify` 0.55, `agent-completion-report`
/ `tree` 0.5. All 21 dedup-suppressed again; nothing filed.)

**SO: RESOLVE EVERY MEMBER AND COUNT THE ONES WHOSE STATUS IS ACTUALLY A
FAILURE.** `pending`, `completed` and `skipped` all mean not-a-failure; a member
missing from the active record is archived, so read its terminal status rather
than assuming. **If the failed count is 0, every `failure_rate` on the run is
answering "was this skill invoked during some goal's window?" and none of them is
about skill quality** — report the confound and route nothing.

⚠ **A PRECHECK SWEEP CAN MANUFACTURE A MEMBER, AND THAT CLASS IS PERMANENT —
measured 2026-08-15 (bravo, `uname -r` 6.8.0-137-generic).**
21 candidates, set = `{'g-115-6326', 'g-335-816'}`, both real goal ids, so the
4-member test above passes. Resolved: `g-335-816` archived/completed as always,
and **`g-115-6326` is `status: skipped`** — terminated by
`unblock-parent-status-sweep` (precheck Phase 0.5b.7, "parent resolved without
action needed") **minutes earlier in the same iteration as this scan**. Again
zero of the members is a failure; all 21 dedup-suppressed, nothing filed.

The mechanism is NOT the cache-locality one this block otherwise describes, and
it does not decay. A sweep-terminated goal is never EXECUTED, so by construction
it has no journal outcome and no `phase-12-productivity` close — there is no
local evidence that could have landed. `_resolve_window_outcome` therefore falls
to its `return 'failure'` default with certainty, not by accident of which box
read it. **Every goal any Phase-0.5b sweep closes becomes a false-failure member
for whatever skills ran in its window, on every box, forever.** Those sweeps
(0.5b.6/7/8) close goals routinely and Phase 0.5b.8.5 exists precisely to surface
that they did, so this is a standing source rather than a rare one. Practical
consequence: when a member's status is `skipped`, check `outcome_note` for a
sweep prefix before treating the member as evidence of anything — a sweep close
is the strongest available proof that the goal did NOT fail, because nothing ran.

Read the progression, not just the current test: each discriminator here was
written from the run that had just defeated its predecessor, and each was then
defeated in turn — first by a 2-member set, then by 4 real ids. Expect this one
to need the same treatment. The durable form is "resolve the evidence to the
claim being made"; no particular COUNT is the discriminator, because the join can
always widen in a way that satisfies a count-shaped test while every member stays
false.

⚠ **AND A ZERO HERE IS THE SAME DEFECT WITH THE SYMPTOM INVERTED — READ
`diary_coverage.ceiling_ratio` BEFORE BELIEVING IT.** Measured 2026-08-16 (alpha,
`uname -r` 6.8.0-137-generic, own-cloud): **0 candidates**, and
`--min-failures 1` also returned 0 across all five agents — the first zero after four
consecutive 21-candidate runs. That reads as the confound clearing. It is not. The
join's own self-assessment says `classifiable_ceiling: 166` against
`invocations: 22932` = **`ceiling_ratio: 0.0072`**, with fleet totals
`success 5084 / failure 2 / unknown 17846` (77.8% unknown). The detector could see
**0.72%** of the data.

Cause is the same read-through cache named above, seen from the other side: the join
classifies against each agent's LOCAL `execution-diary.jsonl`, and on this box every
agent's local slice is a few hours wide — alpha `08-15T19:11..08-16T03:11` (30 of 4579
invocations in span), echo and foxtrot both stuck on `08-06`, zeta on `08-04`, and
**bravo on `07-15`, a month stale**. Per-agent in-span coverage ran 0.38%–1.09%. So
whether this scan reports 21 false candidates or 0 real ones is decided by which
8-hour slice this box happens to hold, not by fleet health.

The zero is the more dangerous reading, and this block's own line "Common case is 0
candidates (a healthy fleet has no skill failing)" is what makes it land — it supplies
a ready explanation for a number produced by blindness (guard-2499: a detector that
goes quiet reads as fixed). **A ratio near 0 means the run is a coverage measurement and
NOT a skill-quality measurement — report that and route nothing, exactly as for the
21-candidate confound.**

⛔ **CORRECTED 2026-08-16 (alpha, `uname -r` 6.8.0-137-generic): THE
INSTRUCTION THAT STOOD HERE FOR FOUR HOURS WAS UNFOLLOWABLE, AND ITS CLOSING CLAIM WAS
BACKWARDS.** It said to "print `ceiling_ratio` beside the candidate count, every run" and
that "no code change is needed to see this; the field is already computed and simply is
not read." Measured, three probes:
  1. `skill-evaluate.py reconsolidation` EMITTED (until g-115-4215, 2026-10-04) **no
     `diary_coverage` key at all** — the whole payload was 5 keys (`reconsolidation_candidates`, `candidate_count`,
     `threshold`, `agents_scanned`, `window`). `grep ceiling_ratio core/scripts/skill-evaluate.py`
     returns **zero matches**; the field lives in a DIFFERENT script.
  2. `skill-attribution.py --with-outcomes --json` does not emit it either — top-level
     keys are `agents_scanned / distinct_skills / per_skill / total_rows / window_since`.
  3. It is computed at `skill-attribution.py:322-326` inside `compute_join()`, and the
     only downstream reads were `join['failing']` and `join['per_skill']`. **It was computed
     and DISCARDED on every run, by every caller** (until g-115-4215).
So it is not merely "not read" — it is not EMITTED, and printing it requires a code change.
This is itself a written-never-read computation, i.e. S4.5 detector (a) firing on the
scan's own instrumentation; recorded here rather than filed, per the product-first
generation rule.

**WHAT IS ACTUALLY FOLLOWABLE — use this, it is one command and it is what separated the
two readings:** run `--min-failures 1` as a positive control. If it ALSO returns 0, you
have distinguished nothing yet; a 0 at both thresholds is consistent with "no failures"
AND with "cannot see failures", and nothing in the reconsolidation output can tell them
apart. Treat such a 0 as **coverage-unverified** and route nothing — do not read it as a
healthy fleet, and do not read a later non-zero as a regression. The real ceiling is
`diary_coverage` in the command's own output (g-115-4215; it used to need a hand read of
`compute_join()`'s diary spans).
(guard-3992; guard-359 — verify a field a SKILL.md names is actually emitted before
instructing anyone to read it; guard-2421 — the positive control is the whole discipline
that remains once the unfollowable half is removed.)
⚠ **SUPERSEDED BY g-115-4215 (2026-10-04).** The 08-16 corrections above (alpha and zeta,
independently) agreed that `diary_coverage` was computed in `compute_join` and DISCARDED by
every command, `skill-evaluate reconsolidation` included. That command now emits it (pinned by
`test_cmd_reconsolidation_zero_candidates_still_emits_a_nonnull_ceiling`), so read it from THIS
command's output: a `None` there is a regression, not "coverage unknown". The lasting rule is
**guard-2046**: a step naming BOTH a command AND a capture list is an unverified pairing, so
verify the command emits the fields before instructing anyone to read them.

NOT FILED AS A GOAL, deliberately (standing product-first directive's generation
half): all 21 were dedup-suppressed on the measured run, so nothing spurious is
reaching the queue today and the harm is latent. Encoded in the reasoning bank
and here, in the INSTRUMENT, so the next scan does not re-derive it — the same
remedy S1 and S4a above already use (rb-7613; guard-1984: a guardrail cannot
outvote the instrument it guards). If a future scan finds dedup NOT suppressing
these, that is when it earns a goal: 21 advisory "refine this skill" goals against
healthy skills would spend product-lane capacity, which is a real product cost.

✅ **THE POPULATION SELF-CLEARED, AND THAT IS THE MECHANISM CONFIRMED RATHER THAN
MERELY ARGUED — measured 2026-08-16 (echo, `uname -r`
6.8.0-137-generic, run WITHOUT `--apply`): `reconsolidation --min-failures 2`
returned **0 candidates**, distinct failing-goal members **0**.** Against 21
candidates on 08-12, 08-14 (twice) and 08-15 across two boxes. **No skill was
refined, no SKILL.md was touched, and nothing was filed in between** — so the 21
did not improve, their WINDOW aged out. That is the strongest available evidence
that the rates were answering "was this skill invoked during some goal's window?"
and never "does this skill fail": a genuine quality signal cannot go to zero
without an intervention.

Two consequences for the next reader. **(1) Do not read a 0 here as the defect
being fixed** — the sweep-close source described above is structural and
permanent, so the population will return the next time a Phase-0.5b sweep
terminates a goal while skills are running. **(2) Do not read its RETURN as a
regression either.** Both directions are the calendar. Run it read-only first
(as this pass did): `--apply` costs nothing when candidates are 0, but the whole
point of the marker is that a non-zero run needs its members resolved BEFORE any
filing, and read-only makes that ordering the default rather than a discipline.

⚠ **THE "WINDOW AGED OUT" READING ABOVE IS NOT ESTABLISHED — A SAME-DAY PEER BOX
STILL READ 21, WITH THE SAME SOLE MEMBER.** Measured 2026-08-16T07:57 (bravo,
`uname -r` 6.8.0-137-generic, read-only): **21 candidates,
distinct failing-goal members = 1 → `g-335-816`**, identical top rates to the
08-12/08-14/08-15 runs (`fresh-eyes-tree` 1.0, `aspirations-verify` 0.55, `tree`
0.5). If the window had aged past `g-335-816` it could not still be the sole
member here. So the 0-vs-21 split is between BOXES, not between MOMENTS, and the
✅ row's calendar explanation is one live hypothesis rather than the finding.

**`ceiling_ratio` is the discriminator, and it is box-local — read it before
choosing between the two explanations.** Same day, three boxes: alpha's box
**0.0072** → 0 candidates (diagnosed as coverage-blindness in the marker above);
bravo's box **0.0337** → 21. A 4.7x coverage difference produced opposite
verdicts, and the per-agent map shows why — the fleet diaries are read-through
caches, so each box holds a different slice (on bravo's box: alpha 18 MINUTES / 2 of
4587 invocations, bravo 8h / 22 of 5005, echo 686 of 4123). Two same-day zeros
now carry two different explanations, and this 21 favours coverage over calendar.
CAVEAT, left visible rather than reconciled: the ✅ run's clock-time is not
recorded, so a run strictly after this one cannot be fully excluded — record the
HOUR, not just the date, on any future row here.

✔ **SETTLED — COVERAGE, NOT CALENDAR. The caveat above is discharged by a
same-box REPEAT, which is the one measurement neither prior row took.** Measured
2026-08-16T12:1x (alpha, `uname -r` 6.8.0-137-generic,
read-only, strategic scan `time_cadence`): **0 candidates at `--min-failures 2`
AND at `--min-failures 1`, distinct failing-goal members 0**, with
`ceiling_ratio` **0.0072 — identical to four decimal places** to this box's
~04:00 reading while `invocations` moved 22932 → 23080. That run is strictly
AFTER bravo's 07:57 / 21-candidate run, so the sequence on one calendar day is
alpha=0 (04:00) → bravo=21 (07:57) → alpha=0 (12:1x). **A window that had aged
past `g-335-816` cannot un-age**, so no calendar account survives this ordering;
a box-local diary slice, stable across hours, predicts it exactly. Do not spend
another pass re-litigating the ✅ row's hypothesis.
The per-agent map is the mechanism in one line, and alpha's box holds a sharper case
than any recorded: **bravo's diary here begins `2026-07-15T17:10` — a MONTH
stale** — while alpha's own is an 8h slice (`08-16T03:55..12:09`, 30 of 4612
invocations in span) and echo/foxtrot sit on `08-06`, zeta on `08-04`. So this
box can classify 166 of 23080 invocations and every peer's failure evidence is
invisible to it. PRACTICAL RULE: `ceiling_ratio` is a property of the READING
BOX, so never compare a candidate count across boxes without it, and never read
two boxes disagreeing as a change over time. The repeat-on-one-box is the cheap
discriminator — it costs one extra call and it is what closed this.

**Independently corroborated from the OTHER box the same day, by the other
repeat** (bravo, `uname -r` 6.8.0-137-generic, read-only,
`--min-failures 2`): two bravo readings BRACKET the peer zero — 07:57 and
**12:15** — and the distinct failing-goal member set is exactly `{g-335-816}` in
both. So each box repeated itself and each stayed put: alpha at 0 twice, bravo
at its sole member twice, across the same interval. A calendar account would
have to age past that goal on the echo/alpha boxes while not aging past it on the bravo box over
the identical hours, which is a box-local property — i.e. coverage, arrived at
from the non-zero side. Merged rather than chosen: the two blocks answer the
same question by different routes and neither subsumes the other.

**One rule the alpha row does not carry, and it is the trap on the non-zero
side: the candidate COUNT moved 21 → 20 between those two bravo readings while
the member set did not move at all.** That is the same denominator-drift the S3
block warns about, and reading the 21 → 20 as change would manufacture a trend
out of nothing. **Compare the MEMBER SET, never the count** — on either side of
a cross-box disagreement.

**THE SLICES ARE NOT RANDOM PER BOX — THEY ARE ONE SHARED HISTORICAL WINDOW PLUS
THE RESIDENT AGENT'S LIVE ONE, WHICH SHARPENS "box-local" INTO SOMETHING
PREDICTABLE.** Measured 2026-08-16T15:5x (zeta, `uname -r`
6.8.0-137-generic, read-only): 0 candidates at BOTH `--min-failures 2` and `1`,
distinct members 0, `ceiling_ratio` **0.0086** (199 of 23160) — a third box
landing in the coverage-blind regime. The per-agent map is the new part: alpha
`08-01T23:29..08-02T07:31`, bravo `08-02T00:05..07:42`, echo `08-01T23:34..07:41`,
foxtrot `08-01T23:37..07:37` — **four non-resident agents sharing ONE ~8h window
two weeks stale, to the minute** — while zeta (the box's own agent) reads
`08-16T07:42..15:52`, live. In-span invocations ran 29–49 against 4163–5030 total,
i.e. ~1% each. So a box does not hold "a slice"; it holds the slice its ONE
resident agent is currently writing, plus whatever single historical pull seeded
the rest. That predicts the cross-box disagreement above exactly — bravo's box could
still see `g-335-816` because ITS resident write covered that window — and it
means a fleet-wide reconsolidation verdict is not obtainable from any single box
by any threshold. Do not spend a pass tuning `--min-failures` against it.

⚠ **THAT "ONE RESIDENT LIVE + ONE SHARED SEED" SHAPE IS A SPECIAL CASE, AND MORE
LIVE DIARIES MADE COVERAGE WORSE, NOT BETTER.** Measured 2026-08-17T01:1x (echo,
`uname -r` 6.8.0-137-generic, own-cloud, read-only): **THREE of
five agents are live and share a common start window** — alpha
`08-16T16:36..08-17T00:28`, bravo `08-16T16:15..08-17T01:09`, echo (resident)
`08-16T16:53..08-17T00:54` — while only TWO sit on a stale seed (foxtrot
`08-07T15:20..22:56`, zeta `08-07T22:13..23:16`). So what varies across boxes is
HOW MANY peers have had a recent pull, not "resident vs seeded".

And the count went the wrong way: `ceiling_ratio` **0.0035 (82 of 23300) — the
LOWEST in this marker**, below the 0.0086 zeta measured with only ONE live diary.
In-span invocations were 22/24/18/10/8 here against zeta's 29–49 each. The reason
is structural: a fresher diary is not a WIDER one. Three agents going live moved
their ~8h spans forward in time without lengthening them, while the invocation
ledger is ALL-TIME and still growing. **So `ceiling_ratio` trends DOWN as the
fleet accumulates invocations, regardless of fleet health** — never read a falling
ratio as degradation, and do not expect "get more diaries live" to lift it. The
binding constraint is span WIDTH against an all-time denominator.

Two smaller firsts, both on the discipline this marker prescribes. The positive
control **DISCRIMINATED for the first time**: 0 candidates at `--min-failures 2`
but **1** at `--min-failures 1` — so this run is NOT the undecidable "0 at both"
case, and a reader who ran only the default would have seen a bare 0 and learned
nothing. And resolving that single member reproduced the pending-member tell
exactly: `g-335-1153` is **`status: pending`**, which has no outcome to fail, so
**0 of 1 is a real failure** and nothing was routed. Attribution reported
`failing_count=6` at the ledger level against 1 surfaced candidate — read that
gap as coverage, not as suppression working.

⚠ **AND THE SEEDED PEERS DO NOT SHARE ONE WINDOW EITHER — THERE IS NO "SEED
EVENT" TO REASON ABOUT.** Measured 2026-08-17T08:2x (alpha,
`uname -r` 6.8.0-137-generic, own-cloud, read-only): **0 candidates at BOTH
`--min-failures 2` and `1`, distinct members 0** — the undecidable case — with
`ceiling_ratio` **0.0073 (170 of 23387)**. One live diary (alpha, resident,
`08-17T00:06..08:06`) and four peers on **three DIFFERENT stale dates**: bravo
`07-15`, zeta `08-04`, echo and foxtrot both `08-06`. Against zeta's row above
(four peers sharing ONE ~8h window to the minute) and echo's (three live, two
seeded), that is a third distinct shape in three readings.

So the per-box picture is not "resident live + one shared seed" and not "N live":
each peer's slice is whenever THAT peer's diary was last pulled to THIS box, and
those pulls are independent. Two consequences. A month-stale bravo slice sits
beside an 11-hour-stale echo slice on the same box, so no single staleness figure
describes a box. And `ceiling_ratio` held at 0.0073 against alpha's own 0.0072 of
the day before while `invocations` moved 23080 -> 23387 — a fourth reading pinned
in the 0.003-0.009 band across four boxes and two days, which is the band's real
claim: it is a property of span-width-vs-all-time-denominator, not of fleet health,
and it will not be lifted by peers going live. Route nothing; report the confound.

⚠ **"THOSE PULLS ARE INDEPENDENT" IS FALSIFIED, SO A SEED EVENT *IS* SOMETIMES A
REAL THING TO REASON ABOUT — read the peers' START times before generalizing.**
Measured 2026-08-17T10:4x (foxtrot, `hostname` laptop-host, `uname -r`
6.6.87.2-microsoft-standard-WSL2, own-cloud, read-only): **0 candidates at BOTH
`--min-failures 2` and `1`, distinct members 0** — the undecidable case again —
`ceiling_ratio` **0.0088 (206 of 23439)**, a FIFTH reading in the 0.003-0.009 band
and now across three kernel families. But the shape is the header's own opposite:
my four non-resident peers share ONE window whose starts fall inside **41
minutes** (zeta `08-05T17:35`, echo `17:48`, alpha `18:05`, bravo `18:16`, all
ending `08-06T02:09..02:13`), while foxtrot (resident) is live
`08-17T01:45..09:43`. Four pulls landing in a 41-minute span is one seeding event,
not four independent ones.

So BOTH shapes recur, and neither generalizes: zeta's 08-16 box and this box show
a batched seed, alpha's 08-17 box shows three genuinely different dates. What is
common is only the CONSEQUENCE the row above states correctly — per-agent spans
are ~1% of each agent's invocations (0.57%-1.09% here) and no fleet-wide verdict
is obtainable from any single box. What does NOT follow is that a shared window is
evidence of anything having been reasoned about, or that a staleness figure can be
read off one peer. PRACTICAL RULE: report the per-agent span TABLE, never a
summary staleness; and if you are tempted to explain a box's shape, check whether
the peer starts cluster before attributing it to independent pulls. (guard-2849 —
this header generalized one box's shape into an ALWAYS/NEVER, which is the same
shape its own S1/S3 blocks warn about; both rows kept per this file's no-collapse
practice, since the disagreement is the finding.)

FOLDED — SAME-BOX REPEAT ~5h LATER (foxtrot, same host and kernel,
2026-08-17T16:1x, read-only): **0 candidates at BOTH `--min-failures 2` and
`1`**, distinct members 0, `ceiling_ratio` **0.0085 (201 of 23576)**, and the
four peer diaries are the SAME batched seed to the second (zeta `08-05T17:35`,
echo `17:48`, alpha `18:05`, bravo `18:16`, all ending `08-06T02:09..02:13`)
with foxtrot live `08-17T07:56..16:01`. Two additions, both cheap. The seed is
STABLE across hours on one box — peer slices are not re-pulled opportunistically
— which is what makes the repeat-on-one-box discriminator usable at all. And the
ratio fell 0.0088 -> 0.0085 while `invocations` rose 23439 -> 23576 with every
span unchanged: the "declines as the all-time denominator grows, regardless of
fleet health" claim now measured on consecutive SAME-BOX readings instead of
inferred across boxes, which is the one comparison a per-box quantity supports.
Sixth reading in the 0.003-0.009 band. Also `--failing-invocations --json`
reported `failing_count=1` against 0 surfaced candidates — read that gap as
coverage, never as suppression working.

⚠ **NEW FLOOR — THE BAND'S LOWER BOUND IS NOT 0.003. Measured 2026-08-18T07:2x
(echo, `uname -r` 6.8.0-137-generic, own-cloud, read-only): 0
candidates at BOTH `--min-failures 2` and `1`, distinct members 0, `failing_count`
0, `ceiling_ratio` **0.0026 (61 of 23792)** — below every prior reading, so quote
the band ~0.0026-0.104 (top 09-10: a 40d peer span).** Its one addition is the
cleanest instance of the decline claim available: this box read **0.0035 with the
SAME 3-live/2-seeded shape** on 08-17T01:1x, so a same-box, same-shape pair one day
apart shows the ratio falling (0.0035 -> 0.0026) purely as `invocations` grew
(23300 -> 23792) — no confound from a changed diary shape, which every earlier
same-box pair had. Live spans here: alpha `08-17T22:23..08-18T06:45`, bravo
`08-17T16:27..08-18T00:32`, echo (resident) `08-17T23:19..07:22`; seeded: foxtrot
`08-07T15:20`, zeta `08-07T22:13` — the SAME 08-07 pair echo recorded on 08-17,
i.e. those two peer slices have not been re-pulled in 11 days. ⛔ **THE BAND IS A
SPAN ARTIFACT, NOT A COVERAGE GAUGE — read `diary_windows` and in_span/windows
BEFORE interpreting any ratio** (4/2/7/12/25 here). `classifiable_ceiling` counts by
diary SPAN (`skill-attribution.py:288`) while classification counts by WINDOW, so a
sparse-wide diary inflates the ratio with NO classifiable capacity behind it
(**guard-4566**, which was filed ABOUT this passage on 2026-08-20 and never edited
it — guard-1984). Measured 2026-09-10T23:3x (bravo): ratio **0.0826**, and
alpha's **27.8d / 2-window** diary alone supplied **69.7%** of the fleet ceiling at
907 in_span-per-window against a 2.2-38 fleet range. A HIGH reading is span news,
not coverage news; the in-band/out-of-band test above is void whenever any peer
span is non-contiguous.

⛔ **THE RATIO DOES NOT ONLY DECLINE — "trends DOWN as the fleet accumulates
invocations, regardless of fleet health" is FALSIFIED by a same-box, same-day
pair.** Measured 2026-08-18T19:4x (echo, `uname -r`
6.8.0-137-generic, own-cloud, read-only): 0 candidates at `--min-failures 2`,
distinct members 0, `ceiling_ratio` **0.0039 (93 of 23981)** — against THIS box's
own 07:2x reading of **0.0026 (61 of 23792)** twelve hours earlier. The ratio
ROSE 50% because the classifiable ceiling grew 61 -> 93 (+52%) while invocations
grew only +0.8%. So the denominator's growth is the SLOW term and span width is
the fast one; a peer diary being re-pulled moves this far more than accumulation
does. The decline claim was built on pairs where the spans happened to hold still
— it describes those intervals, not a law. **Read the ratio as span-width news,
in either direction, and do not predict it from the invocation count.**
Consequence for the standing advice: "it will not be lifted by peers going live"
is now the part to distrust; here it was, by 50%, in half a day.

Everything the band exists for still holds — **0.0039 is squarely inside
~0.0026-0.009, so this run remains a COVERAGE measurement and not a
skill-quality one; nothing routed.** Second recorded instance of the positive
control DISCRIMINATING rather than returning the undecidable 0-at-both: 0 at
`--min-failures 2`, **1** at `--min-failures 1`, with `--failing-invocations`
reporting `failing_count: 7` at the ledger level. Read that 7-vs-0 gap as
coverage, never as suppression working. NOTE the `per_agent` sub-keys are NOT
`first`/`last`/`in_span`/`total`/`windows` — reading those returned `None` for
all five agents here, which is guard-2046 again (a capture list is prose and
nothing checks the command emits those names). Print `per_agent` raw before
naming its fields; `ceiling_ratio` is the discriminator and it is emitted.

✔ **THE PEER SEED IS STABLE ACROSS DAYS, NOT MERELY HOURS — which is what makes the
repeat-on-one-box discriminator usable at all.** Measured 2026-08-19T15:2x (foxtrot,
`hostname` laptop-host, `uname -r` 6.6.87.2-microsoft-standard-WSL2, own-cloud,
read-only): **0 candidates at BOTH `--min-failures 2` and `1`, distinct members 0** —
the undecidable case — `ceiling_ratio` **0.0084 (204 of 24237)**, inside the
~0.0026-0.009 band, so this is a COVERAGE measurement and not a skill-quality one.
Routed nothing. `--failing-invocations` reported `failing_count: 1` against 0 surfaced
candidates; read that gap as coverage, never as suppression working.

Its one addition: my four peer diaries are the SAME batched seed measured on this box on
2026-08-17 at 10:4x AND 16:1x — zeta `08-05T17:35`, echo `17:48`, alpha `18:05`, bravo
`18:16`, all ending `08-06T02:09..02:13` — now unchanged across **two calendar days and
~29 hours**, with only the resident diary advancing (foxtrot `08-19T06:56..15:21`). The
prior claim was "stable across hours on one box"; three readings spanning two days make it
stable across days. That matters because every discriminator in this marker rests on
repeating a reading on ONE box and expecting the slice to hold — if peer slices were
re-pulled opportunistically, a same-box repeat would prove nothing. Note also
`diary_windows` (14/17/21/14/10 here) is the field to read beside the span: 24-47
in-span invocations against 4410-5193 totals, i.e. ~0.5-1.0% each, unchanged in shape
from every prior row.

```
Bash: py -3 core/scripts/skill-evaluate.py reconsolidation --min-failures 2 --apply
Parse the JSON result.
FIRST: report the coverage ceiling beside the candidate count. A near-0 ceiling_ratio, a
nonzero goal_status_check.failure_windows_status_unknown, or any read_errors means this
run is a COVERAGE measurement, not a skill-quality one: report that and route nothing.
Output: ">> Skill reconsolidation: {candidate_count} candidate(s) | classifiable ceiling {diary_coverage.classifiable_ceiling}/{diary_coverage.invocations} (ratio {diary_coverage.ceiling_ratio}), classified {diary_coverage.classified_invocations} | {len(filed)} NEW filed | {len(suppressed_dedup)} open-dedup | {len(suppressed_closed_recent)} closed-dedup | {len(deferred_by_cap)} over cap"
FOR EACH c in reconsolidation_candidates[:5]:
    Output: "  [{c.skill}] failure_rate={c.failure_rate} distinct_goals={c.distinct_failing_goals} priority={c.reconsolidation_priority} recent={c.recent_failing_goals[:3]}"
FOR EACH f in filed:
    Output: "  filed {f.goal_id} (reconsolidate:{f.skill})"
IF apply_refused: Output: "  --apply REFUSED, nothing filed: {apply_refused}"
# Fail-open: any error is logged and the scan CONTINUES to S5. Never blocks the scan.
# A filing that times out but lands is self-corrected by next-cadence dedup (idempotent).
# Advisory-only: filed goals REVIEW the skill, never auto-modify it.
```

## Phase S5: Signal Triage and Action

Route signals to the appropriate action based on severity. This is where
observation becomes work.

```
# Single-writer cadence stamp: reaching S5 means the scan ran end-to-end
# (signals were collected in S1-S4) regardless of whether any fired.
# Read by orchestrator Phase 1.5 AND strategic-scan-cadence-check.py (precheck
# 0.5e). ⚠ NOT WRITING IT RE-ARMS THE CADENCE EVERY ITERATION — it does NOT
# disable it (`:139` exit 0 = FIRE when unset; a stale stamp fires too, `:6`).
# This line asserted the opposite until 2026-08-27, measured after the scan
# fired 3x running on deferrals that never reached S5 (guard-3503: reason was
# false, conclusion survives). **SKIPPING THE PHASE BODIES? WRITE THE STAMP
# ANYWAY** — the one irreducible action here. Trace: world/readings/strategic-scan-readings.md.
# Routed through verified-wm-set.sh (write -> read-back -> assert -> retry-once)
# so a silent drop FAILS LOUD instead of re-firing the scan every iteration
# undetected (g-115-1416; the bare write form dropped a stamp 2026-06-13). This
# stays the single writer of the slot (guard-155); the verified wrapper only
# hardens the write mechanism, it does not add a second writer.
echo "\"$(date +%Y-%m-%dT%H:%M:%S)\"" | Bash: verified-wm-set.sh last_strategic_scan

IF len(signals) == 0:
    Output: ">> Strategic scan ({scan_trigger}): no signals -- environment is healthy"
    Bash: echo "Return to orchestrator"
    RETURN

# Sort by severity, cap at max_signals_per_scan
signals.sort(key=lambda s: {"HIGH": 0, "MEDIUM": 1, "LOW": 2}[s.severity])
signals = signals[:strategic_scan.max_signals_per_scan]

high_signals = [s for s in signals if s.severity == "HIGH"]
medium_signals = [s for s in signals if s.severity == "MEDIUM"]
low_signals = [s for s in signals if s.severity == "LOW"]

Output: ">> Strategic scan ({scan_trigger}): {len(signals)} signal(s) detected"
FOR EACH signal in signals[:5]:
    Output: "  [{signal.severity}] {signal.type}: {signal.description}"

# ── HIGH signals: create investigation goals immediately ──
FOR EACH signal in high_signals:
    # Find the most relevant active aspiration for this signal
    target_asp = (signal.aspiration if signal has aspiration
                  else find_aspiration_by_category(signal, compact))
    IF target_asp:
        goal_title = "Investigate: " + signal.description[:80]
        # Check for duplicate goal titles in target aspiration
        IF no similar title exists in target_asp.goals:
            goal_json = {
                title: goal_title,
                description: "Strategic scan detected: {signal.description}\nEvidence: {signal.evidence}\nAction: Investigate root cause and determine corrective action.",
                status: "pending",
                priority: "HIGH",
                category: signal.get("category", target_asp.goals[0].category),
                participants: ["agent"],
                origin_signal: "investigate:strategic-scan-{signal.type}"
            }
            echo '<goal_json>' | Bash: aspirations-add-goal.sh --source {source} {target_asp.id}
            Log: "STRATEGIC SCAN: HIGH signal -> created investigation goal in {target_asp.id}"

# ── MEDIUM signals: invoke create-aspiration with context ──
IF medium_signals:
    invoke /create-aspiration from-self with:
        scan_context: medium_signals  # Phase E3 will pick these up

# ── LOW signals: store in working memory for spark enrichment ──
IF low_signals:
    # Store signals for Phase R2 of routine spark and Phase E1 of create-aspiration
    low_signals_json = [{"type": s.type, "description": s.description,
                         "categories": s.get("categories", []),
                         "nodes": s.get("nodes", [])} for s in low_signals]
    echo '<low_signals_json>' | Bash: wm-set.sh strategic_scan_signals
    IF exit 0: Log: "STRATEGIC SCAN: {len(low_signals)} LOW signals stored"

# Journal the scan
echo '{"date":"<today>","event":"strategic_scan","details":"{len(signals)} signals: {len(high_signals)} HIGH, {len(medium_signals)} MEDIUM, {len(low_signals)} LOW, trigger: {scan_trigger}"}' | bash core/scripts/evolution-log-append.sh
Bash: echo "Return to orchestrator -- continue to next phase"
```

## Chaining

- **Called by**: `/aspirations` orchestrator (Phase 1.5, conditional)
- **Calls**: `experience-read.sh`, `tree-read.sh`, `reasoning-bank-read.sh`, `aspirations-add-goal.sh --source`, `wm-set.sh`, `silent-gap-audit.py --apply` (Phase S4.5 — 4-detector + rb-245 + dedup orphaned-asset audit), `skill-evaluate.py reconsolidation --apply` (Phase S4.6 — failing-invocation skill reconsolidation, advisory Investigate goals, exact-origin_signal dedup, bounded by g-115-4215), `/create-aspiration` (for MEDIUM signals)
- **Reads**: Aspiration compact data, experience entries, tree summary, reasoning bank, Self, config
- **Writes**: Working memory (`last_strategic_scan`, `strategic_scan_signals`, `portfolio_health_signal` slots), investigation goals (HIGH signals), evolution log
- **Source routing**: All `aspirations-*.sh` calls receive `--source {source}` from the orchestrator

## Return Protocol

See `.claude/rules/return-protocol.md` — last action must be a tool call, not text.
The terminal action is `wm-set.sh` (strategic_scan_signals slot) or
`aspirations-add-goal.sh`. Never end with a text summary of signals observed.
