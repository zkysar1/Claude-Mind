# Rationale: The Unchanged-Since Ledger for iteration-open Findings

Referenced from `core/scripts/finding_ledger.py`, the ledger wiring and `--dispose` in
`core/scripts/iteration-open.py`, the `fp_view` / `fp_ignore` / `fp_off` keys of the lane
registries in `core/scripts/precheck-always-run-battery.py` and
`core/scripts/precheck-medium-battery.py`, and the `iteration-open-ledger.json` entry of
`core/config/session-manifest.yaml`. Explains why a finding is fingerprinted by the lane
that produced it, what each lane's fingerprint covers and leaves out, and why a recorded
no-op expires (g-115-12270).

## Why a ledger, and why the lane fingerprints and not iteration-open

iteration-open printed every finding its batteries returned as if it were new. Most are not:
the same lanes re-fire with the same content, and each entry re-derived the same no-op by
re-running the lane read-only and reading its JSON. The goal's notes carry the cost from
five agents on four boxes: about 50,000 tokens to disposition 17 findings at one entry,
8 of 9 findings unchanged at another, and 170,000 tokens between loop entry and the first
claim at the tight zone.

The printed detail cannot carry the answer. It is count-only (`candidates=2`), so "unchanged"
and "same count, different members" print identically. The only code that sees what the lane
reported is the battery that parsed its payload, so the battery files the fingerprint
(`fp`) beside the finding and iteration-open only compares it. A finding whose battery filed
no fingerprint is never collapsed, which is the whole of the fail-open story: a broken
helper, an unparseable payload or an unregistered battery costs the saving and nothing else.

## Why the fingerprint is the whole payload minus what moves, and not the count

A count alone is enough only where the count IS the event: `inbound-drain` reports the items
it moved in that run. Everywhere a payload lists the members
behind a count (every lane in the table below except those named there), the count can stay
equal while the members change, and a collapse over that is the one error the ledger must not
make: a changed finding rendered as unchanged removes a decision from the reader.

So the fingerprint hashes the lane's whole parsed payload with every key in `VOLATILE_KEYS`
and the lane's `fp_ignore` dropped at every depth and every list put in canonical order
(`payload_fingerprint`, `lane_fingerprint`). Member content is in it; member order is not.

## Why a deny-list, and the one rule for what goes on it

The list of left-out keys is a deny-list on purpose. Forgetting a key that moves makes a
finding print in full, which is what iteration-open did before the ledger. Listing a key that
carries a decision hides a change. A deny-list fails in the first direction, an allow-list in
the second, and a structural test pins that no `fp_ignore` entry intersects the keys a lane's
own `finds` reads.

The rule for an entry: **a fingerprint key must define the finding, not the scan.** Leave a
key out when it is a clock (an age, a timestamp, a ratio of an age to an interval, a cache
suffix on text) or a counter of a population the payload does not list. Do not leave out a
counter whose population the payload enumerates: the members carry the change and the counter
is redundant, but ignoring it where members are NOT listed would hide growth.

## Why one lane carries a view, and one carries no fingerprint

A deny-list on key names cannot express "this payload is a verdict plus a working set".
`lane_fingerprint` therefore accepts an `fp_view`: a function from the payload to the part of
it that defines the finding. A view narrows only on a positive, and hands any payload of a
shape it does not recognise back whole.

**user-blocker-escalation-check** reports `all_clear == False`, which is its state for the
whole of every 72-hour digest window. The payload beside that flag is a 15.5 KB working set:
every goal routed to the user (42 on the measured box), the schedule's two hour counters and a
population block. What a reader dispositions is the schedule verdict and what the sweep did,
so the view keeps `results` only as the SET of per-goal actions (`would_wait`,
`would_escalate`, `escalated`, `failed`). One more goal that would wait does not change the
set; a goal turning to `would_escalate`, a digest falling due, a failed delivery and a changed
stall finding each do. The membership of the waiting list is deliberately not part of the
finding: it gained a goal in the 31-minute window while the verdict stayed "not due".

**precheck-eval** carries no fingerprint (`fp_off`, with its reason as the value). Its
`flags` carry per-flag mandated actions: `temp-pressure:temp_drain_stalled` means invoke
`/drain-temp` THIS iteration, and a mandatory flag renders byte-identically to a report-only
one (guard-7335, measured: a flag disposed as report-only in at least two iterations while its
drain goal sat 55.8 hours past its maximum). A no-op recorded once against such a flag would
read as settled on the entries after it. A fingerprint for this lane was built, tested and
removed for that reason: it held steady across 31 minutes by looking only at the flags and the
checks that raised them, and the stability was the problem, not the cure. The lane can be
fingerprinted; this is a choice. What would change it is g-115-7285 classifying the flags into
those that hold and those that call for action, after which only the holding ones may collapse.

## The per-lane table

Evidence status of the left-out keys is stated after the table. "Count alone" asks whether the
printed count would be enough to tell this lane's findings apart.

| Lane | Reports | Fingerprint covers | Left out | Count alone enough? |
|---|---|---|---|---|
| inbox-alert-age-check | `candidate_count` | whole payload, `candidates` members | `scanned` | No: `candidates` names the alerts |
| user-blocker-escalation-check | `all_clear == False` | view: schedule verdict, set of actions, delivery, skip counters, stall findings, degraded-sweep flags | which goals wait, `scanned`, `eligible`, three population counters, two schedule hour counters | There is no count; the verdict is the finding |
| dependency-timeout-check | `candidates`, `escalated`, `needs_user_notification`, `blocked_view_measured == False` | whole payload, the three lists with members | `scanned`, `prose_only_dependencies`, `skipped_below_threshold`, `skipped_cooldown` | No: the lists name goals |
| directive-mix-check | `on_directive_ok == False` | verdict, `finding`, `floor_pct`, the focus set and its block reasons | the rolling window: `closes_total`, `closes_on_directive`, `excluded_no_stamp`, `on_directive_pct`, `top_aspirations` | There is no count; a flip of the verdict is the change |
| handoff-aging-check | `candidate_count` | whole payload, `candidates` members, `lane_split`, `inbound` | `scanned`, `scanned_pending`, `matched_count`, `age_basis_breakdown` | No: `candidates` lists the handoffs |
| board-ask-age-check | `own_aging_count`, `takeover_eligible_count` | whole payload, `own_aging` and `takeover_eligible` members | `posts_read`, `asks_assessed` | No: the aging asks are listed |
| inbound-drain | `drained`, `rejected`, `quarantined` | whole payload | nothing | Yes in effect: the count is this run's work and `failed` is the only list |
| pending-questions-migrate | `filed`, `left_behind` | whole payload | nothing | No: `results` carries the per-file tallies behind the totals |
| completed-not-closed-drain | `slate` non-empty | whole payload, `slate` members | `population` (fleet counters) | No: the slate names goals |
| world-script-crlf-check | `offenders` | whole payload | nothing | No: `offenders` lists them |
| close-phase-skip-check | `skipped` | whole payload, `skipped`, `bump_noop`, `indeterminate`, `role_signals` | nothing | No: members are listed |
| tree-write-conflict-check | `new_diverged` | whole payload, `nodes`, `conflicts`, `fence` | nothing | No: nodes and conflicts are listed |
| aspirations-recover-recurring (two variants, each under its own label) | `recovered` | whole payload, `goals` | nothing | No: `goals` names them |
| monitor-stale-check | `completed_count`, `candidates` | whole payload (quiet state is `skipped` and `run_dir`) | nothing | No: `candidates` is a list |
| precheck-eval | `flags` | NOTHING: `fp_off` | the whole lane | Not applicable: prints in full every entry (guard-7335) |
| blocker-recheck | `matches_found`, `cleared` | whole payload, `details` | nothing | No: `details` is the list behind the counts |
| defer-recheck | `cleared`, `would_clear` | whole payload | nothing | No: `would_clear` names goals |
| precondition-defer-recheck | `cleared`, `would_clear`, `uncovered_gate_goals` | those lists with members, `cleared`, `skipped_uncovered_gate` | `details` (the per-goal working set the lane's own comment keeps out of what counts as a finding), `eligible`, `evaluated`, `scanned`, `skipped_free_form`, `reason` | No: both lists name goals |
| defer-citation-parity-check | `flagged` | the flagged goals (`no_capture`, `partial_capture`) and `flagged` | `goals_scanned`, `defers_total`, `defers_naming_an_id`, `defers_asserting_a_dependency` | No: the count says nothing about WHICH defers |
| defer-scope-coverage | `total_keyable` | `total_keyable`, and per lane `keyable`, `by_token`, `input_caveat` | `total_excluded`, `total_unkeyable`, `unkeyable`, `unkeyable_samples`, `total` | The headline IS a tally of a population nobody lists, so a count is the finding; the per-lane and per-token breakdown stays in, so a shift between lanes at an equal total still changes it |
| recurring-starvation-check | `file_failures`, `starved` | `starved` members, `file_failures`, `multiplier`, `deduped`, `filed` | `stats`, `ratio`, `declared_ratio`, `selector_excess_ratio` (all three ratios are the age again) | No: `starved` lists the goals |

The sentinel battery, the deferrable battery and the entry checks file no fingerprint, so
their findings print in full as before.

**Evidence status of the left-out keys.** Of the 43 keys on the lists above, 33 were observed
to move between the three probe passes described below. The other 10 were not observed to move
and are listed by class: each is a counter of, or a sample from, a population its payload does
not list, beside a key of the same kind that did move. They are `human_blocked_defer` and `human_blocked_only`
(user-blocker; the second is derived from `scanned` and the first population counter),
`scanned` and `prose_only_dependencies` (dependency-timeout), `closes_on_directive` and
`excluded_no_stamp` (directive-mix), `skipped_free_form` (precondition-defer-recheck),
`defers_naming_an_id` and `defers_asserting_a_dependency` (defer-citation-parity-check) and
`unkeyable_samples` (defer-scope-coverage). If one of them were to define a finding, listing
it would hide a change; none does in any payload read.

## Why a recorded no-op expires, and why twice

A fingerprint proves the content did not MOVE. It cannot prove the content was ever
understood, and guard-6142 measured what happens next: a finding disposed as a no-op for six
consecutive iterations without once being run, hiding a structural defect underneath. Its
cadence is to open any finding skipped for more than about three consecutive iterations, even
when the count has not moved. The ledger enforces both halves of that:

- **Age.** A disposition older than 24 hours (`ITERATION_OPEN_LEDGER_MAX_AGE_H`) prints in full.
- **Entries running.** A disposition printed collapsed for 3 entries (`ITERATION_OPEN_LEDGER_MAX_RUNS`)
  prints in full. This is the bound that binds in active use, because a busy loop spends three
  entries in well under 24 hours. Only an entry that printed the row collapsed spends one: a
  `--json` run, a dry run, and an entry in which the content moved do not.

Nothing measured picks 24 or 3. The 3 is guard-6142's own number; the 24 caps how long a
standing finding can go unread when entries are far apart. Rows are pruned after 7 days, which
also caps the effective age bound at 7 days whatever the override says. A mistyped override
falls back to the default and never to "no bound". An expired row prints in full with what it
was last dispositioned as, and says which bound it hit.

## Why reducer-side, machine-local, and preserved

The ledger is agent-wide state, so a worker Body neither reads nor writes it, the same split
the precheck budget meter makes (the role signal is `BODY_ROLE`). A worker's entry prints every
finding in full and never offers `--dispose`. In `session-manifest.yaml` the file is
`sync_tier: machine_local` (another box's reading of its own lanes says nothing about this
box's) with `recovery_action: preserve` (a recovered session is not a reason to forget a
disposition the reducer wrote). A test must never write a live ledger: `ledger_path()` answers
None under pytest unless a test names a path.

## Why --dispose records only a no-op, and what it attaches to

Only a no-op is a thing the ledger can hold. A disposition that files a goal or sets a defer
changes state, and so changes the content the next fingerprint sees. The command needs a reason
(the reason is what the next entry prints) and accepts only a finding the LAST entry printed
with a fingerprint, so a name typed from memory is refused.

It attaches to the fingerprint of the last entry, not to the content at the moment you type it.
If a second entry ran between your read and your disposition, the disposition attaches to that
unread entry's fingerprint. The row therefore records the `entry` timestamp of the run it came
from, and `--dispose` prints it. A refused spec makes the whole call exit non-zero even when
another spec in the same call was recorded.

The wrapper `iteration-open.sh` sniffs `--dispose` and skips its report persistence: it saves
any stdout as the entry's report and runs completeness checks on it, so a dispose call would
overwrite the saved report of the entry it refers to.

## What was measured, and what the measurement cannot show

Both batteries were driven through their own `run()` with the meter stubbed, in report-only
mode (no `--apply`), on one live fleet box on 2026-11-04: two passes about two minutes apart
and a third 31 minutes later. Of the 10 lanes that reported a finding in at least one pass:

- With only the first ignore lists, 7 held one fingerprint across all three passes and 3 moved:
  user-blocker (population and clock counters), precheck-eval (counters in healthy checks and
  in the flagged check) and precondition-defer-recheck (its working set).
- After the user-blocker view and the precondition additions, 8 of the 9 lanes that can
  collapse held one fingerprint. The ninth, precondition-defer-recheck, moved because
  `would_clear` gained a goal. That is a real change and the ledger prints it in full.
- The tenth, precheck-eval, is `fp_off`.

What 31 minutes on one box cannot show: drift over hours (a rolling-window lane moves when a
window boundary passes), payloads produced by `--apply` (a worker may not run it on agent-wide
state; keys it adds can only make a finding print in full), and the finding-state payloads of
lanes that produced no finding in any pass. `board-ask-age-check` was measured clean, and its
board counters that did not move in the window (`answered_count`, `beyond_reach_count`) count
the same growing board, so a longer window is expected to move them (inferred, not measured). `blocker-recheck` and `defer-recheck` moved on scope counters but produced no
finding and clear their matches when applied, so no standing finding exists to collapse; they
stay on the whole-payload default rather than carry a list built without a finding in hand.
`blocker-recheck`'s `skipped` block mixes scan breakdowns with `malformed`, a health counter,
and could not be left out wholesale in any case. The first entry that carries a finding from
any of these should refine its list from a measurement.

## What this deliberately does not do

- It does not key the PRECHECK-SKILL verdict on findings new since the skill's last stamp. That
  verdict still counts a collapsed finding as present; changing what loads the skill is a
  safety-sensitive loop decision of its own. Carried by g-378-14174.
- It does not classify flags into holding and actionable (g-115-7285), and so it does not
  fingerprint precheck-eval.
- It does not fingerprint the sentinel battery, the deferrable battery or the entry checks.
  Carried by g-378-14174, which measures which of their lanes repeat before adding any list.
- It does not re-measure the per-iteration context cost from the banner. That needs a reducer
  iteration: a worker has no ledger and its banner is not the reducer's. The 50,000-token
  reading stands unmeasured against the new behaviour until one does. Carried by g-378-14173.

## Cross-references

- guard-6142 - a no-op disposed every iteration decays into "never read"; the source of the
  3-entry bound
- guard-7335 - a count-only precheck-eval finding hides per-flag mandated actions; why that lane
  is `fp_off`
- rb-12439 - keep a recurring-alarm discriminator on the signal's CONTENT, never its name:
  fingerprint-dedup would have swallowed the most important instance. The reason the bounds
  exist and the reason the fingerprint is taken from the payload
- guard-4093 - `completeness` and `status` are orthogonal; an all-unchanged report beside a
  blind stage is "no new findings; N stage(s) blind", never an all-clear
- rb-11188 - a quiet lane has three encodings; a fingerprint is filed only for a lane that
  produced a finding, so a lane that did no work never carries one
- g-115-7285 - the flag classification that would let precheck-eval collapse
- `core/scripts/finding_ledger.py` - fingerprint, file format, classification
- `core/scripts/tests/test_finding_ledger.py`, `test_iteration_open.py`,
  `test_precheck_always_run_battery.py`, `test_precheck_medium_battery.py` - the pins
- `.claude/rules/rationale-extraction.md` - why this lives here and not inline
