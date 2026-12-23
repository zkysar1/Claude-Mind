# Rationale: /reflect --full-cycle Step 5.55 (Weakness Analysis)

Referenced from `core/config/reflect-modes/full-cycle.md` step 5.55 and from the docstring of
`core/scripts/weakness-signals.py`. WHY the step is one script call plus judgement, and the
measured traps behind each part of the script. This is the narrative that used to sit inline
in the step (moved here by item 317 of the LLM-reduction inventory, 2026-12-20); the facts and
dates below are the ones the step carried.

## Who writes what

`weakness-signals.py` is the ONE writer of the report's script-owned keys: `signal_baseline`,
`last_analyzed`, `analysis_count` (and an empty `weaknesses: []` when the file is new). It
writes them in a single atomic write per run. The model decides the weaknesses (matches,
new entries, severity, goals) and passes them to a separate `--update-weaknesses` run, which
writes `weaknesses` alone (ids, dates, counts, status, `remediation.goal_id`; item 404).

Until item 317 the step had the model bump `last_analyzed` / `analysis_count` itself by an
Edit of the same YAML file the script had just written in the same pass. Two writers of one
file, one of them a hand read-modify-write, is the shape behind the 27-hour unparseable report
described under "Read `notes` first" below (that incident was a hand-written prose note, so the
link to counter Edits is our inference, not a measured cause). One writer removes the shape.

Call the script ONCE per pass. It advances the window on every run that writes, so a second
call in one pass spends the signal (measured 2026-08-08: the first call consumed a signature
signal and the second saw none) and now also counts a second analysis.

## Windowed signal sources (g-115-2002 / sig-27 CONFIRMED)

Several raw signals are MONOTONIC CUMULATIVE counters that never stop firing once they cross
an absolute threshold: they measure lifetime accumulation, not recent activity, so they do not
discriminate. `utilization.times_active` is the worst: Phase 0.5a runs
`guardrail-check.sh --context any --phase pre-selection`, `matches_context("any")` is
unconditionally True, and `matches_phase` filters on STATIC rule-text keywords
(PHASE_PRE_SELECTION_KEYWORDS), not the runtime condition. So every guardrail whose text
matches those keywords increments about once per iteration whether or not it genuinely fired,
making times_active iteration-correlated (top about 3500). Backpressure `rollback_history` is
lifetime-cumulative the same way.

The fix: snapshot each signal's value at the end of every pass into
`weakness_report.signal_baseline`; the next pass thresholds on the DELTA since that baseline,
and for the guardrail counter, on the delta ABOVE the iteration-correlated background, so a
guardrail signals only when it fired more than the per-iteration keyword-match rate. Only the
signal INPUTS change; the synthesis is the model's. (The guardrail half is now history: even
windowed, the counter carries no fire information, so the source is retired outright, below.
The windowing doctrine stands for pattern totals and any future counter-derived source.)

Signature windowing (g-115-1905): lifetime counters stop discriminating on a mature store
(127/722 guardrails matched the old lifetime `times_active >= 3`; guard-054 sat at 3520 because
the precheck guardrail-check mass-matches about 58 rules every iteration). The baseline lives in
weakness-report.yaml `signal_baseline:` (advisory-ratchet shape, same pattern as
meta/audit-baselines.yaml) and is advanced by the script.

The windowing is SCRIPT-SIDE (guard-399: mechanical arithmetic is script baseline; model
synthesis on top). The two implementations met at the 2026-07-11 g-115-2022 merge: upstream
carried equivalent model-side pseudocode (signature total-advance gate; guardrail
delta-minus-median-background). The script supersedes it: signatures get true WINDOW accuracy
(delta_confirmed/delta_total over >= 3 outcomes, < 0.70 signals); guardrails get windowed
deltas with ambient discrimination (>= ambient_mult x the median of nonzero deltas); baseline
seeding and storage are the script's. Script-enforced beats model-discretionary (Phase 3.7
doctrine): do not re-inline the windowing math in the step.

## Baseline schema (g-115-4110)

The script writes `signal_baseline` on every non-seeding run that writes (unless
`--no-baseline-update`). It snapshots ALL active guardrails and signatures, not only the ones
that signalled, so one that crosses threshold next window is measured from its value now; it
runs on every pass, including passes with fewer than 2 signals that skip synthesis, so the
window never stalls. The schema is THREE keys:

    captured_at            ISO timestamp of this pass
    guardrail_times_active {guard_id: utilization.times_active} for active guards
    signature_outcomes     {sig_id: outcome_stats} for active signatures

There is NO `rollback_count` and NO `pattern_totals`. Those names appeared only in the old
pseudocode and were never written by anything; a reader who queried them got an empty dict and
could conclude the pattern source was structurally silent. It is not: measured 2026-07-30,
`signature_outcomes` carried 55 entries while `pattern_totals` read as absent. Backpressure is
windowed by TIMESTAMP, so it needs no baseline count. rb-245 applies to reading this file as
much as to the stores it describes: enumerate the artifact's real keys before concluding a
source is inert.

## Schema gates (rb-245)

Before the signature and guardrail computation the script runs `audit-schema-gate.sh` on
pattern-signatures.jsonl (`outcome_stats.accuracy,outcome_stats.total`) and guardrails.jsonl
(`utilization.times_active`). The step used to run both by hand and SKIP the script when one
failed. The script keeps that meaning: a gate that does not pass drops both windowed sources
for this run and leaves `signal_baseline` as it was, and the failure is a `notes` line. Do not
`--override` a gate; fix the field paths in the script. The guardrail gate stays although the
guardrail source is retired: it protects the script's computation, not the retired consumption.

## Read `notes` first (g-115-4974)

`notes` is the ONLY channel that tells a genuine clean from a degraded run; both render as an
empty signal list. The script fails SAFE on an unreadable weakness-report.yaml: it computes
without a baseline, writes nothing (baseline or counters) so it will not clobber recoverable
content, and says so in `notes`, which the step's parse list did not name until 2026-08-04, so
nothing downstream ever saw it. Live instance: a prose note in weakness-report.yaml had been
written as an unquoted multi-line plain scalar whose continuation line began
`into it: this pass...`; YAML reads that `: ` as a mapping key, so the whole 48KB report
(2 weaknesses, 2202 guardrail + 61 signature baselines) went unparseable and the lane returned
a VACUOUS zero for about 27h while looking exactly like a healthy pass. guard-465 / guard-1091
class: a wrapper reporting "no signal" when the probe never ran is not a measurement of zero.
A failed backpressure or experience read is now a `notes` line too, and that source's status is
`unreadable`, never zero. Repair: convert multi-line plain scalars to block literals
(`key: |-`), verify every parsed string still appears verbatim in the pre-repair text, and keep
an off-tree backup first (archive-before-delete.md).

## The guardrail source is RETIRED (g-115-2141, re-applied by g-115-2470)

Retired 2026-07-14 by g-115-2141; re-applied 2026-07-17 by g-115-2470 after the ac3730ea31d7
sync merge silently dropped the retirement. The script's `guardrail_signals[]` output is
deliberately NOT consumed, and it is not in the script's `signals[]` union.

- (a) guard-841 spirit: a weakness signal must reflect GENUINE activity. times_active
  increments on keyword-scan matches, so even a WINDOWED delta measures keyword-match rate.
  Windowing satisfies the freshness letter of guard-841, but the counter never contained fire
  information to begin with.
- (b) times_active cannot distinguish a real fire from a keyword-scan bump; no arithmetic
  downstream of the counter can recover a distinction the counter never recorded.
- (c) residual false-signal paths survive the script's nonzero-median x2 ambient filter (which
  DOES defeat the uniform-cohort shape that killed the inline variant; pass 19: 61 guards all
  delta=31, nonzero-median 31, threshold 62, zero signals): the <6-movers path
  (AMBIENT_MIN_COHORT) thresholds at bare min_delta, and a guard whose rule text matches about
  2x more scan keywords than the cohort clears 2x-median EVERY pass, a chronic false positive
  carrying zero fire content. Empirical yield: 19 passes, zero real weaknesses (origin lineage,
  inline variant); 6 passes, zero (script variant).

RE-ADD CONDITION: only when guardrail-check.py logs REAL fires (action_hint ran AND surfaced an
issue) as a field DISTINCT from keyword-scan matches. A real_fires_since_baseline delta can then
replace the retirement; a keyword-bump-derived signal never can (guard-841). The script still
computes and baselines guardrail deltas for schema stability and a clean future re-add.

## Experience source: inert, and its zero is structural

`relative_advantage` IS NOT A FIELD ON EXPERIENCE RECORDS as written today. Measured 2026-08-22:
the key was present on 0 of 20 recent records and no similarly-named key existed anywhere in
the schema, which was {archived, archived_date, category, content_path, created, goal_id,
hypothesis_id, id, reasoning_chain, retrieval_stats, summary, type, tree_nodes_related,
verbatim_anchors}. A separate corpus-wide count on another agent (2026-08-02) found it on 3 of
1041 rows. So the old filter (`relative_advantage < -0.1`, >= 3 negatives, clusters of >= 2 by
category) read a missing key and yielded 0 on nearly every pass: "no negative experiences" was
not what that zero meant (guard-1641: a 0 is ambiguous between counted-zero and never-produced;
here it was the latter). The script now reports the presence count and `field_absent: true`
with `negative: null`, so the inertness is visible instead of reading as a clean. The same
filter still runs when the field is present. This is not a fresh finding: rb-8048, rb-7831 (an
AND-threshold silently becomes unreachable as its sources are individually and correctly
retired) and goal g-115-5115 already own it. File nothing new for it.

The ">= 2 signals" gate is NOT an AND across sources: both surviving sources append one signal
per item, so either alone opens the gate as soon as it has two items. Measured fire #132:
signature signals 0, backpressure rollbacks inside 14d FOUR, gate open on backpressure alone.
"Passes routinely end at 1 signal" is a property of a quiet backpressure window, not of the
gate, and it flips without anything being fixed.

## Backpressure source: `rolled_back_at`, and events not rows

The timestamp key on a rollback row is `rolled_back_at`. There is NO `timestamp` key, so a
filter on `timestamp` matches nothing and reports a confident "0 within 14d". Measured
2026-09-25: 0 by `timestamp`, 3 by `rolled_back_at` (mc-1220, mc-1287, mc-1359), on 50/50 rows
carrying the key (guard-3459). The script counts rows with the key missing
(`rows_missing_rolled_back_at`) or not a timestamp (`rows_unparseable_rolled_back_at`); they
never signal. The window is a timestamp filter (14 days by default), self-contained, with no
baseline dependency; the g-115-2002 upstream variant used a baseline.rollback_count slice, and
the timestamp filter was kept at the g-115-2022 merge.

COUNT EVENTS, NOT ROWS. At fire #132, three of the four rows were mc-1060 / mc-1093 / mc-1094
stamped 2026-09-07T08:14:03 / :06 / :08, one batch rollback five seconds wide, so the raw 4
collapsed to 2 distinct events. A per-row append inflates EVENT multiplicity into SIGNAL
multiplicity, the direction that manufactures a "weakness" out of a single backpressure
incident. The script chains rows less than `--event-gap-seconds` (default 60) apart into one
event and emits one signal per event, carrying the rows' meta_change_ids and their
strategy_file::field targets. Whether a rollback is still current state (fire #104: the micros
slot is the fix-date index) stays the model's judgement.
