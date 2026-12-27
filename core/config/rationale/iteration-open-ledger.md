# Rationale: The Unchanged-Since Ledger for iteration-open Findings

Referenced from `core/scripts/finding_ledger.py`, the ledger wiring and `--dispose` in
`core/scripts/iteration-open.py`, the `fp_view` / `fp_ignore` / `fp_off` keys of the lane
registries in `core/scripts/precheck-always-run-battery.py` and
`core/scripts/precheck-medium-battery.py`, the `_FP` table of
`core/scripts/precheck-deferrable-battery.py`, and the `iteration-open-ledger.json` entry of
`core/config/session-manifest.yaml`. Explains why a finding is fingerprinted by the lane
that produced it, what each lane's fingerprint covers and leaves out, and why a recorded
no-op expires (g-115-12270; the deferrable battery's lanes, g-115-14266).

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
| precondition-defer-recheck | `cleared`, `would_clear`, `uncovered_gate_goals`, `uncovered_gate_would_clear` | those lists with members, `cleared`, `skipped_uncovered_gate` | `details` (the per-goal working set the lane's own comment keeps out of what counts as a finding), `eligible`, `evaluated`, `scanned`, `skipped_free_form`, `reason` | No: both lists name goals |
| defer-citation-parity-check | `flagged` | the flagged goals (`no_capture`, `partial_capture`) and `flagged` | `goals_scanned`, `defers_total`, `defers_naming_an_id`, `defers_asserting_a_dependency`, `covered_by_structured_predicates` and its `_count` (g-115-13342: rows the precondition lane owns, added after the probe passes below) | No: the count says nothing about WHICH defers |
| defer-scope-coverage | `total_keyable` | `total_keyable`, and per lane `keyable`, `by_token`, `input_caveat` | `total_excluded`, `total_unkeyable`, `unkeyable`, `unkeyable_samples`, `total` | The headline IS a tally of a population nobody lists, so a count is the finding; the per-lane and per-token breakdown stays in, so a shift between lanes at an equal total still changes it |
| recurring-starvation-check | `file_failures`, `starved` | `starved` members, `file_failures`, `multiplier`, `deduped`, `filed` | `stats`, `ratio`, `declared_ratio`, `selector_excess_ratio` (all three ratios are the age again) | No: `starved` lists the goals |

The sentinel battery and the entry checks file no fingerprint, so their findings print in full
as before. The deferrable battery's lanes are in their own table below.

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

## The deferrable battery's lanes (g-115-14266)

The deferrable battery filed no fingerprint, so `--dispose 'deferrable-battery/<lane>=<reason>'`
was refused ("did not print it with a fingerprint") and every one of its findings printed in full
at every entry. Read back from the two survey reports below, which the unchanged battery wrote: 0
of 8 findings in one and 0 of 9 in the other carried `fp`. It now files one per finding. `_judge`
takes it over what the finding was read from (`_fp_basis`), and the `_FP` table holds each lane's
`fp_ignore` and `fp_view`, the keys the other two batteries put on their lane dicts:

- **A JSON lane:** its parsed payload, with `VOLATILE_KEYS` and the lane's `fp_ignore` dropped at
  every depth and the lane's `fp_view` applied first.
- **A text lane that prints one JSON object when it fires** (`l1-skew-cadence`): that object, plus
  its stderr when stderr is not blank, because the lane's finding is `\S` over stdout and stderr.
- **Any other text lane:** `{rc, text}`, the text being stdout and stderr: what the finding's
  regexes were matched against. Its `fp_view` is built by `_text_view`. `strip` cuts a counter or
  an age out of every line. `keep` narrows the report to the lines the lane's finding regexes match,
  for a lane whose report lists its standing population beside the finding and whose matching lines
  carry the members. A `keep` that matches nothing hands the whole report back, so a finding raised
  by rc alone is never fingerprinted over nothing.

A finding read from a body cut at the 4 MB cap files none: what was cut is part of what the lane
reported, and a fingerprint over the prefix would collapse a finding whose tail changed. (A JSON
lane over the cap is BLIND; this reaches a text lane only.) A finding whose fingerprint is absent,
because the helper cannot load or the body was cut, prints in full and cannot be disposed.

| Lane | Reports | Fingerprint covers | Left out | Evidence (survey of g-115-14266) |
|---|---|---|---|---|
| defer-drift-check | `drift_count`, `drifted`, `uncovered_ids` | whole payload: `drifted` and `on_schedule_expiry` members, `open_audit_goal_ids` | `scanned` (the population read), `hours_past` (an age), `audits_moot`, `audits_kept`, `retire_skipped` (open-audit counts) | named: read in one pass, the other was blind; the audit keys from the shape (g-378-15802) |
| reason-less-blocked-check | `reason_less_count`, `reason_less`, `uncovered_ids` | whole payload | `scanned` | moved: 5153 to 5155 |
| reclaim-defer-audit | `by_category.c`, `by_category.unknown` | view: the payload minus `total`, minus categories a and b in `by_category` and in `records` | `scanned_at` (a clock), `total`, the a and b counts and records | clock moved: 16:03:03 to 16:13:34. The a and b population was not seen to move; the view follows the lane's own words ("category c is the actionable finding") |
| hardcoded-scope-audit | `tier_counts.active-scope`, `roots_skipped`, `files_scanned` read as zero | view: the verdict, `roots`, `roots_skipped`, whether any file was read, the active-scope literals by file and text | the other tiers' literals (913 examined, each with a line number), `files_scanned`, the other tier counts | shape: the payload (347,317 B) was identical across both passes. Both passes' finding was `roots_skipped=1`: the survey process had no `$WORLD_PATH`, so the lane skipped `world/conventions` and said so, and a scan that read that root was not measured. The view follows the structure: each of the 913 literals carries a line number, which an edit to a scanned file would move (inferred, not measured) |
| unblock-parent-status-sweep | `candidates`, `archive_degraded` | whole payload | `details` (a trace of EVERY blocked goal examined, with its parent's status), `scanned`, `eligible`, `archived_ids_resolved` | `details` moved in 18 of 39 rows beyond `age_hours`: the `reason` and `parent_status` prose embeds the parent's elapsed hours ("last fired 231.3h ago" to "231.4h"); the three counters did not move in the window and are populations |
| abandoned-claim-check | `RELEASABLE` and `DEAD-HOLDER` rows | the matching rows (goal, claimant, title) | the `hold` rows, the carrier lines, the header counters, `age=Nm` | moved: hold rows, header counters and carrier ages changed. No matching row existed in either pass, so the row shape comes from the script's print statement |
| check-tests-no-live-agent-wm | rc 1 | whole report | the three census lines (`scanned:`, `newly-scanned`, `shell-scanned`) | named: read in one pass, the other was blind |
| closed-against-own-note-check | `flagged(>=high)=N` | whole report | `scanned=`, `with_note=`, `any_marker=` | moved: 236 to 238, 229 to 231, 77 to 78 |
| completed-not-closed-cadence | `[cnc-triage]` lines | whole report | the `scanned : N` line | moved: 4811 to 4809 |
| displaced-id-audit | `DANGLING N`, `STALE CITATIONS ... N` | whole report | the `scanned` and `swept` size lines, and the `evicted goal ids known` census line | named: one partial reading, the stdout kept from the pass that hit the 90 s limit (the other pass dropped the lane over its budget). The per-id citation counts and the class counts are expected to move with the corpus, so this lane is expected to re-open often (inferred, not measured). The census line (g-115-14980) is the size of the evicted-id set, a population the report does not list; it grows with every eviction of any goal, so it is left out on the rule alone, not on a measured move |
| dropped-field-audit | `live=`, `unparseable=`, `unreadable=` | whole report | `files_offered=`, `files_parsed=`, `rebuilds_found=`, `projections_dropped=` | named: one pass |
| guardrail-pair-audit | `novel=N` | whole report | `tok=` (a sampled token on each pair line) | moved: five pair lines changed only their `tok=` |
| hand-command-audit | `handed to the user: N` | whole report | the `scanned N transcript(s), N assistant text block(s)` line | named: one pass; the transcript grows every turn |
| narrative-clobber-audit | `CLOBBERED=N`, rc 1 | the `CLOBBERED=N` line and the rows marked `<==` | the newest-writes table and the reclassified counts | named: one pass, no clobbered row in hand; the table lists the newest narrative writes whatever their verdict |
| recurring-precondition-sweep | `skipped_on_error=N` | whole report | `lastAchievedAt -> <clock>` | moved: the dry run prints its own clock |

Lanes with no entry are fingerprinted whole: the payload minus `VOLATILE_KEYS` for a JSON lane, the
whole report for a text lane. No deferrable lane is `fp_off`. precheck-eval is the lane whose
count-only line hides a mandated action (guard-7335); the deferrable lane that mandates an action,
the cadence battery, prints it in the finding itself (`CADENCE FIRE <ritual> (phase N) ->
<dispatch>`, and an escalation names the dispatch it demands), so a disposition recorded against it
is a disposition of a line that says what to do. That is a reading of the cadence lane and of
`_judge_cadence`; whether another lane's count-only line hides a mandated action was not audited
lane by lane.

**What was measured.** The battery was driven through its own `run()` in report-only mode (no
`--apply`), the meter stubbed and its end-record log redirected to a scratch agent directory, on
one fleet box (`uname -r` 6.8.0-142-generic) on 2026-11-16: pass A started 16:00:05Z, pass B 16:07:48Z,
every lane's stdout and stderr saved. The saved outputs were then replayed through the final
`_judge` with nothing re-run. Of the 47 registered lanes, 1 is held by decision
(`repo-hygiene-sweep`) and 4 are apply-only and held in a dry run (`unchecked-write-ratchet`,
`domain-term-ratchet`, `domain-leak-marker-ratchet`, `domain-leak-hostname-ratchet`); none of the
five was ever run, so their findings are fingerprinted whole with no rule built from evidence. Pass A
(300 s budget) read 36 lanes, 2 more hit their time limit and were blind, and 4 were dropped as
over budget; pass B (600 s budget) read 39 and 3 hit their limit and were blind. 35 lanes were read
in both. Of those, 7 reported a finding in both passes and 6 held one fingerprint across them. The
seventh, `l1-skew-cadence`, differed only through a line on stderr: pass B's `wm-set` call timed out
under that load and the lane printed a diagnostic, which is part of what it reported and so moves
its fingerprint. Replayed with stderr set aside, both passes give the same fingerprint.
`scar-tissue-cadence` and `completed-not-closed-cadence` reported a finding in pass B only, and it was the same stderr diagnostic. `stalled-goal-ratchet` was read by
neither pass.

**What this measurement cannot show.** It is one box in one afternoon. Every rule marked "moved"
moved between two passes started 7 min 43 s apart; none was measured over hours, so a lane whose
population counters move slowly (a corpus census, a claim list) is expected to re-open a collapsed
finding well before the 24 hour bound (inferred, not measured). Six rules (the "named" rows) rest on
one reading of their lane, and a single reading cannot show what moves. Most lanes reported no
finding in any pass, so the shape of their finding state was not read; that is why they sit at the
whole-report default, where a key kept wrongly re-opens a finding early and a key dropped wrongly
hides one. The survey process had no `$WORLD_PATH`: `hardcoded-scope-audit` reports the root it
therefore skipped, and no other lane's output was checked for the same effect. Nor has the collapse
run in a real reducer entry: the ledger is machine-local and reducer-side, and a worker Body's
iteration-open prints every finding in full (`off_reason: "worker Body"`), so the end-to-end pin
drives the real battery through iteration-open's own ledger code with the lanes stubbed.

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

**A row that takes no record is not refused** (g-391-398). The entry prints rows that `--dispose`
cannot record: a finding without a fingerprint, and the blind, held and holding ones. In the judged run
of 2026-12-24 a Mind on GPT-6 Luna worked through every list with this command, and 8 of its 13 calls
were refused, 6 of them for a name: the sentinel `force_tree_maintain` three times, the precheck flags
twice. A no-op on such a row needs no command, as the entry's last line says, so the call now says that
too and exits 0: `nothing to record for <name>`. Nothing is recorded, and the row prints in full at the
next entry. The ledger keeps the names of those rows (`last_run.no_record`) to tell them from a wrong
name. The rows of `entry-checks` are never offered as ones that a no-op settles: each names a step that is
due (a run's first aspire, an owed close), so the entry's last line leaves them out, and a call on one says
to do what its row asks.

**What is refused gets the command that is taken.** A name the last entry did not print and a spec
without a reason stay refused with 2. The refusal lists the names that take a record and prints the
whole command, with the reader's own reason in it where there is one. A name stands in that command
only when the typed one means it for certain (the lane without its stage or under another one, a row
pasted whole, whose own detail is not taken for a reason). For a similar spelling the place stays open:
copied as printed, the command would collapse a finding nobody read. Several specs may stand behind one
`--dispose`, as that Mind typed them. A reason typed without quotes arrives word by word, so the words
that name no row go back to the reason before them.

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

- It does not key the PRECHECK-SKILL verdict on findings new since the skill's last stamp. The
  verdict's findings reason counts the findings printed in full: one the ledger collapses to an
  UNCHANGED row no longer makes the skill due on its own, while a finding with no ledger state
  (a cadence entry, an unfingerprinted lane), a moved one and an expired one still do
  (g-378-14174, 68fe511157, 2026-11-20). Letting the stamp decide what loads the skill is a
  safety-sensitive loop decision of its own, and no goal was found carrying it (2026-12-14:
  g-378-14174 is skipped and gone from the store, and no goal description names it).
- It does not classify flags into holding and actionable (g-115-7285), and so it does not
  fingerprint precheck-eval.
- It does not fingerprint the sentinel battery or the entry checks (neither
  `precheck-sentinel-battery.py` nor `orchestrator-entry-battery.py` holds a fingerprint list,
  read 2026-12-14). Measuring which of their lanes repeat has to come before adding any list;
  that measurement was assigned to g-378-14174, which is skipped and gone from the store, so no
  goal carries it now. The deferrable battery's lanes
  were the third battery to get one (g-115-14266); their lists come from the single two-pass
  survey above, and a lane the survey never saw fire sits at the whole-report default.
- It does not re-measure the per-iteration context cost from the banner. That needs a reducer
  iteration: a worker has no ledger and its banner is not the reducer's. The 50,000-token
  reading stands unmeasured against the new behaviour until one does. Carried by g-378-14173.

## The HOLDING class (g-115-7285)

The ledger above collapses a finding a READER already decided about. It cannot help the finding
that needs no decision at all: a mechanism working as designed re-fires with the same content
at every entry, so a count of "N finding(s) need disposition" that is nearly always benign
trains the reader to skip the list, and the one finding that is real inherits the weight of
the standing ones. Measured: every finding of an entry was benign on one box (2026-08-22, 3 of
3) and on a second (2026-08-25, 3 of 3 in the entry read), 7 of 9 on a third (2026-09-24), and
3 of 3 again on 2026-11-24 (below). One
of the benign-looking lines was not benign (a flag that mandated an action, rendered as a
bare count), which is why the class is narrow and each member is a positive test, not a name.

**What it is.** A lane in the always-run battery may carry `holding`, a function from the
lane's own payload to a one-line reason or None. The battery attaches the reason to the finding
(`holding: <reason>`); iteration-open prints that finding under a HOLDING heading, keeps it out
of the ledger, counts it out of "N finding(s) need disposition" and out of the PRECHECK-SKILL
verdict's findings to dispose, and names the holding count on the verdict line. A report with
only HOLDING rows reads "no finding needs disposition; N holding", never "all clean": a holding
lane is not a clean lane.

**Why a predicate on the payload and not a recorded no-op.** A `--dispose` is a claim made once
and re-applied from memory (guard-6142), so it is bounded to 3 entries and 24 h. A holding
predicate is evaluated on the FRESH payload at every entry: the moment one candidate leaves its
cooldown, or the digest falls due, the same lane prints as an ordinary finding in the same
entry. The two are orthogonal, and a holding row never enters the ledger (it has nothing to
disposition and no fingerprint for a `--dispose` to attach to).

**Which lanes, and what each reads** (measured on one box, 2026-11-24, dry run):

| Lane | Finding | Holding when | 2026-11-24 reading |
|---|---|---|---|
| user-blocker-escalation-check | `all_clear=False` | `schedule.read_ok` is true, `schedule.due` is false, and no result row is `would_escalate`, `escalated` or `failed`. `all_clear` is `due and not batch`, so it is false for the whole of every window with no digest owed (guard-4620) | due false, within_cadence, 68.2 h since the last digest, 16 rows would_wait |
| handoff-aging-check | `candidate_count=N` | the candidate list is the whole population, every row has `on_cooldown` true, and nothing was fired, re-routed or mis-routed | 7 of 7 on cooldown |
| inbox-alert-age-check | `candidate_count=N` | same, with nothing fired | 0 candidates, no finding |
| dependency-timeout-check | `candidates=N` | every candidate's `route` is `skip_owner_decided`, the view was measured, and nothing was escalated or queued for notification. Any other route (`notify_user`, `boost_root`, `log_only`) is an action or a post, never holding | 1 of 1 under an owner-decided park |

**The direction of doubt, per guard-3351.** Narrowing what alerts is the silent direction, so
(1) every predicate has committed tests that hand it one genuine action (a candidate off its
cooldown, a digest due with an escalating row, a route that notifies) and expect a counting
finding, and the tests were mutation-proved; (2) an empty candidate list is not holding, it
raises no finding at all; (3) the excluded population stays in the output, under the heading,
every entry; (4) this section states what the class excludes. A missing key, a short list, a
non-bool flag, a predicate that raises (it says so on stderr) and a lane that recorded a
failure are all "counts".

**What it excludes, and when to re-measure.** Only findings whose payload positively shows the
mechanism holding. Re-measure the table when a lane changes what `on_cooldown`, `route` or
`schedule.due` mean, when dependency-timeout-check gains a route, and on any box where a HOLDING
row persists past the lane's cooldown or park window: the first instance of a standing row
that never moves is a defect to read, not a pass (guard-6142 still applies to a row that
never changes).

**What it deliberately does not do.** The sentinel, cadence and deferrable batteries and the
other lanes of this one (recurring-starvation-check, board-ask-age-check, directive-mix-check,
the defer-citation and defer-scope lanes) are not classified: each needs its own measured
predicate, and the first adopter outside the always-run battery should move `_holding_for` into
`finding_ledger.py` rather than copy it. precheck-eval prints its flag NAMES now (the `ids`
kind) instead of a count, so a flag that mandates an action is no longer byte-identical to a
report-only one; classifying its flags into holding and mandated is still open, which is why that
lane stays `fp_off`. Whether a second box reads the same HOLDING rows is measured on the first
box that runs this code after it lands.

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
- g-115-7285 - the HOLDING class above, the flag names on precheck-eval, and the flag
  classification that would let precheck-eval collapse
- guard-4620 - user-blocker-escalation-check's `all_clear` is a delivery-due flag, not a health
  verdict; the reason its predicate reads `schedule`
- guard-3351 - narrowing a detector's alerting population is the silent direction and owes a
  positive control; the four requirements the class meets
- rb-1325 - measure broadly, escalate narrowly: split a composite metric by actionability
- `core/scripts/finding_ledger.py` - fingerprint, file format, classification
- `core/scripts/precheck-deferrable-battery.py` (`_FP`, `_text_view`, `_fp_basis`) - the
  deferrable battery's per-lane rules and what its fingerprint is taken from
- `core/scripts/tests/test_finding_ledger.py`, `test_iteration_open.py`,
  `test_precheck_always_run_battery.py`, `test_precheck_medium_battery.py`,
  `test_precheck_deferrable_battery.py` - the pins
- `.claude/rules/rationale-extraction.md` - why this lives here and not inline
