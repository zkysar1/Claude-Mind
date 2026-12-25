"""precheck-deferrable-battery — one call running every DEFERRABLE-tier precheck lane
under the budget meter, bounded in time and in output (g-115-8001, strangler step 3).

WHY THIS EXISTS. `iteration-open.sh` dispatches the always-run and medium tiers and
used to stop there, so every deferrable lane ran only when a model remembered to
hand-run it. Measured across five agents on five boxes (g-115-8001 progress note):
the tier executed in 4 of 14 iterations that reached it on one box (the other 10
were meter-dropped wholesale at zone tight because the precheck SKILL.md load itself
flips the zone), and when it did run, the cost was not script time but LLM context --
about 25,000 tokens of reducer context to read 44 raw outputs, in ~15 separate Bash
calls. This battery is the same move as precheck-medium-battery (guard-399
amendment 2: change WHO executes it, not the wording of an instruction): iteration-
open runs it as a STAGE inside its own meter window, so no election happens anywhere.

WHAT IT COSTS, MEASURED. Serial: 549-552 s on foxtrot (44-47 lanes); seven lanes were
78% of that (dropped-field-audit 141 s, stalled-goal-ratchet 90 s, displaced-id-audit
56 s, recurring-precondition-sweep 54 s, check-tests-no-live-agent-wm 40 s,
guardrail-pair-audit 29 s, narrative-clobber-audit 20 s). Two groups, run as three
independent hand-runners converged on: the mutating/state lanes (group A) run
SEQUENTIALLY in protocol order; the read-only audits (group B) run in PARALLEL, so the
long lanes overlap the short ones (the order they start in: WHO STARTS FIRST below). echo
measured 41 lanes in ~90 s this way (8 mutating in 10 s, 13 audits in 6 s, 20
ratchets/audits in 70 s); bravo 44 lanes in ~62 s wall at parallelism 5.

BOUNDED, NOT HOPED-FOR. iteration-open kills a stage at 180 s and then reports the
WHOLE stage BLIND, which would discard every finding the lanes had already produced. So
this battery enforces its OWN wall-clock budget (`_BUDGET_S`): a lane not STARTED by the
deadline is reported under `dropped` (reason: over budget), and a lane still running at
the deadline is killed and reported BLIND (rc=124). Both are visible rows -- never a
silent omission (guard-1760) -- and both degrade `completeness`, so a slow box reads
`partial`, never `complete`. That is the bound g-115-7844 asked for (its --apply rc=124
on WSL2 came from an unbounded wrapper): the new stage cannot extend a run past its
own budget plus kill latency.

THE ZONE DOES NOT GATE IT (g-115-14230). The battery asks the meter about every metered lane
with `--zone-exempt`, so the tight-zone drop no longer reaches it: its cost is already bounded
(the budget above, `_OUT_CAP`) and on the measured passes the drop bought no context. Measured
on the five reducers' ledgers, 14 days: 360 of 1,095 rows ran at zone tight and executed 1.5% of
their lane-passes (75.1% at the other zones); each printed the same 45 BLIND rows (4,178 B; median
1,009 B at the other zones) and made the entry `partial`. The meter still drops for every caller
that omits the flag (the cadence rituals' dispatch-time checks keep waiting for budget, guard-7075).

WHO STARTS FIRST, AND WHAT IS NOT STARTED (g-115-13278, g-115-13877, g-115-14112). Slowest-first
alone starved the same tail every run: on a 4-slot box the slow lanes held three slots to the
deadline and the ~28 quick lanes behind them were never started (control: those 28 lanes
alone finished in 25 s). Four rules decide the start. (1) ROTATION: a lane dropped over
budget in the runs just before leads group B, most runs in a row first, then the CHEAPEST
first among the rest (cheapest by what each NEEDS, rule 2). A lane not reached in one run is
first in line in the next, whatever it needs, and a run where a lane got a slot (executed, or
started and went BLIND) ends its streak. That lead is the guarantee a heavy lane keeps: it is
ahead of every lane with no streak, so the order behind it cannot be what keeps it dark, only
the time group B is left (rule 2). Cheapest replaced slowest behind the lead (g-115-14112)
because 20 of the 83 budget-bound rows written under `measured-need-1` executed fewer than 30
of 47 lanes, and the plausible mechanism is the old order: the four slots went to the heaviest
lanes that still fit and the cheap lanes queued behind them to the deadline. Shortest-first is
the order that finishes the most lanes by a deadline on one worker, and the greedy choice on
four; a heavy lane that no longer fits when its turn comes is dropped (a counted row that leads
the next run) and not started to be killed. A replay of those rows gives the direction, not a
size (it holds lane durations fixed and does not model the next run's lead), so the census
(`battery-lane-census.py`) reads the effect from the rows written under `measured-need-2`.
(2) A lane is NOT STARTED when what it needs exceeds the time left:
it would be killed at the deadline and read BLIND, which a crash cannot be told from. It is
dropped instead, the cause named. The need is the larger of the registry `est_s` and what
THIS box measured, read from the same last `_ROTATION_ROWS` end rows the rotation reads: the
90th percentile of the wall time the lane took in the runs where it finished, and the window
it held in any run where a deadline killed it (it needs MORE than that, so the window is
rounded up past it). Only rows of the same mode and the same `host` count; a row with no
`host` predates the field and is kept. A row from a run given MORE time than this one (its
`budget_s` above the larger of this run's budget and `_BUDGET_S`) is not read either
(g-115-15361): a widened run's slowest figures could hold a lane out of every standard run for
the 24 rows they stayed in the window. `est_s` was measured once, on one box, and the same
lane reads about twice as slow on another (dropped-field-audit: 141 s on one, 67 s on
another), so it is the FLOOR for a box with no history, not the box's own figure. Every
over-budget drop carries `consecutive` (runs in a row), `need_s` and `need_src`, and prints
the count in its reason, so a lane that stays dark reads as a lane that stays dark, not as a
routine partial. A lane whose need exceeds the whole budget never starts here at all: it
needs its own cadence and budget. Raising `_BUDGET_S` is not the remedy, and cannot pass
iteration-open's 180 s stage kill.

A KILL STILL ENDS THE STREAK (decided in g-115-13877, not inherited). The streak counts
DROPS. A lane killed at the deadline did get a slot, which is exactly what ends it; keeping
the streak alive across a kill would make `dropped N runs in a row` count runs in which the
lane was started. What the kill changes is the lane's NEED: the window it held becomes its
floor (rule 2), so the next run that cannot give it more drops it as a counted over-budget
drop instead of killing it a second time, and the run after that leads with it. Before this
a kill ended the streak and changed nothing else, so the lane was started mid-queue again
and killed again (pooled over five logs, in 163 budget-bound runs: dropped-field-audit
killed 57 times, hand-command-audit 60).

RESERVED START (rule 3, g-115-12860). The lead fixes the ORDER inside group B, not the TIME
group B is left, and that time kept the three slowest audits dark after their own code was made
fast: group A had left them 21 to 71 s of the 100 s in the five budget-bound runs read, and rule
2 refuses a lane that needs 30 to 70 s with 20 s left. Nor can the figure rule 2 reads heal: a
lane that is NOT STARTED records no `lane_ms`, so a need read off rows from before its code was
fixed keeps the lane dark until those rows leave the `_ROTATION_ROWS` window. So a lane FLAGGED
`reserve` in the registry that has been dropped over budget since it last got a slot (counted as
the rotation counts, `_RESERVE_AFTER`) is RESERVED: it starts at once, beside group A, with the
whole budget ahead of it, tested against its registry `est_s` alone and not against what the box
measured. What rule 2 is for still holds (never start a lane the time left cannot cover: at the
start the time left is the whole budget). A flagged lane that truly needs more than the whole
budget is the one exception to "never starts here at all" above: it is killed at the deadline
and read BLIND, which ends its streak, and the next run drops it by its kill window, so it
alternates a kill and a drop and wants its own cadence with the flag off. A reserved lane takes
slots as a lead does, from the same `jobs`, so its cost is the census's to read: lanes executed
per row, quick lanes dropped, kills beside a reserved start. stalled-goal-ratchet is that lane
and is NOT flagged (g-115-12860, unit 3): reserved, it was killed at its deadline in 25 of its 31
reserved starts across five boxes, because 85% of its time is the selector's `blocked` call and
that needs more than the whole budget beside other lanes; its own cadence is the tick
(stalled-goal-ratchet-tick.sh, called by iteration-close.sh) and the lane is HELD here
(g-115-12860, units 6 and 7).

GROUP B STARTS BESIDE GROUP A (rule 4, g-378-15164, option 2 of g-115-12792). Rules 1 to 3 order and test
the lanes of group B; rule 4 decides WHEN group B starts. Every group B lane is queued into the pool before
the first group A lane runs on the scheduler thread, so group B has the whole budget ahead of it and not what
group A left. Before it, group A ran first and one lane at a time. In 113 budget-bound rows (the relay in
g-378-15164's progress note) group A's `lane_ms` had a median of 54 to 67 s of the 100 s, group B was left a
median of 33 to 46 s, and 112 of the 113 rows dropped lanes (median 13). The lanes themselves are healthy: the
30 lanes a hand-run started at parallelism 4 finished in about 70 s, every rc 0 (g-115-12792's progress note,
echo 2026-10-20). The two groups write DISJOINT goals or fields, one `update-goal` call per field (the audit retirement below
is one call for two). Group A's apply forms clear `defer_reason`, clear or re-stamp `blocker_ref` and restore a
blocked goal's `status` (credential-defer-recheck, g-115-3172), ADD at most one goal each (defer-drift-check,
reason-less-blocked-check), and close moot, unclaimed audit goals (`status` and `outcome_note`,
defer-drift-check, g-378-15802); group B's write `last_shelved_at`, `last_shelve_reason` and `lastAchievedAt`
(recurring-precondition-sweep) and release claims (abandoned-claim-check, claimed goals only), so a concurrent
pair loses no update. A group B audit may read a goal from before a group A apply in the same run, and the next run's
signature diff carries the change. The pool keeps `jobs` workers and group A runs on the scheduler thread
beside them, so up to `jobs` + 1 lanes run at once while group A runs. The census (`battery-lane-census.py`)
reads the effect from the rows written under `measured-need-5`.

OUTPUT IS BOUNDED TOO. One lane (hardcoded-scope-audit) overflowed a 300 KB capture
cap and came back as unparseable JSON, blinding the whole hand-run. Each lane's stdout
is read up to `_OUT_CAP` bytes; a truncated JSON lane is BLIND with the cause named, and
only a short excerpt (never the raw body) enters the report.

THE GOAL-CLOSING SWEEPS RUN DRY. 0.5b.6 / 0.5b.7 / 0.5b.8 (parent-supersession-sweep,
unblock-parent-status-sweep, routing-audit-target-status-sweep) bare-replace a goal's
`outcome_note` (guard-4033: a 5,748 B note destroyed; `_compose_note` is still absent
from all three -- measured 0 / 0 / 0 on 2026-10-06 -- while monitor-stale-check has it).
precheck-medium-battery excludes them for the same reason and its docstring states the
admission predicate: "does it bare-replace a field another agent owns?". So they are
DISPATCHED here (their candidates are findings the reducer must see) but never given
`--apply`; the reducer applies them deliberately via the tier table's Invocation.

REDUCER-ONLY. The lanes' apply forms mutate shared reclaim state and the budget meter's
state file is agent-wide and syncable, so a worker Body gets an explicit SKIPPED report
(never a clean one). Same ruling as iteration-open._meter and precheck-medium-battery.

THE METER IS TOUCHED FROM ONE THREAD (g-115-8001). `meter check` / `meter executed`
are read-modify-write on one JSON file, so a parallel lane calling them would lose records.
Every meter call happens on the scheduler (main) thread; workers only run subprocesses.

Every lane's stdin is /dev/null. A hand-runner's `while read ... done < table` loop let
one lane's command consume the loop's stdin and the LAST row never ran while the summary
looked complete (guard-4527 / guard-2044 / guard-3851). Every registered lane also gets
a row in `lanes[]`, and the report self-checks attempted-vs-registered, so a skipped lane
is a visible missing row rather than a quiet gap.

EVERY FINDING CARRIES A CONTENT FINGERPRINT (g-115-14266). `findings[].fp` is what
`finding_ledger.lane_fingerprint` makes of what the lane reported, so iteration-open can accept
`--dispose 'deferrable-battery/<lane>=<reason>'` and print the finding as one UNCHANGED line on
the next entry while its content holds -- the contract the always-run and medium batteries
already meet. Which keys a lane leaves out of its fingerprint is the `_FP` table. A finding
whose `fp` is absent (the helper cannot load, or the output was cut at `_OUT_CAP`) is never
collapsed and prints in full, as every finding of this stage did before.

Output (guard-424 fail-loud-on-stderr; guard-614 structured on EVERY exit path):
  default -- one human line per lane with a finding, blind, dropped or held, then the
      signature diff (g-115-12183): lanes whose signature CHANGED since the previous
      apply print first (prev -> now), unchanged lanes follow as one-line rows, then:
      [deferrable-battery] N finding / M lanes (mode=apply, completeness=complete, ...)
  --json  -- {checked_at, mode, status, completeness, lanes_registered, budget_s, jobs,
              host, kernel, elapsed_ms, findings, blind, dropped, held, uninterpreted, executed,
              reserved, lanes, witness_failed, sigs, sig_diff, prev_checked_at?, skipped?, error?}

`status` and `completeness` stay ORTHOGONAL (guard-4093): `status` is whether anything
was found; `completeness` is whether every lane that was supposed to run was seen. A lane
with no finding spec is listed under `uninterpreted` with its signature and is NEVER
counted as clean.

PERSISTED BESIDE ITS PRECHECK-END RECORD (g-115-12183, residual of g-115-8001). Every
completed run appends ONE `deferrable-battery-end` row to the SAME
`<agent>/session/precheck-drops.jsonl` the meter's `precheck-end` summary lives in
(fleet-synced per session-manifest.yaml — readable from another box; append-only, so it
OUTLIVES the next apply, unlike the per-agent /tmp report iteration-open clobbers). The
row carries the dropped / blind / held lanes WITH reasons, the executed names, the
`witness_failed` names and every lane's signature (`sigs`). WHY EACH FIELD:

* `witness_failed` -- the third shortfall class. The meter's `executed` op is a
  read-modify-write on the one-shot state file, so a witness call made after `end`
  unlinked it (or one that otherwise failed) was ALWAYS swallowed: `_meter` returned
  None, `_record` discarded it, and the lane still landed in `executed`. The meter's
  `tail_executed` then read lower than the battery's `executed` for no visible reason,
  and `sweeps_dropped=0` read as healthy beside it. The battery must record the
  witness outcome PER LANE, because the state file is gone by the time `end` tallies.
* `sigs` -- the persisted last signature per lane (the follow-up g-115-8001's progress
  note named as not built). The NEXT apply reads the newest earlier `deferrable-battery-
  end` row from that same log and prints changed lanes first, unchanged lanes as
  one-line rows: a standing finding is a diff, not a repetition.
* `lane_ms` -- every lane that STARTED, with its wall milliseconds (g-115-13278). A lane's
  `est_s` was measured on one box and other boxes read slower; this is the per-box figure,
  readable from the log with no hand rerun. A BLIND lane killed at the deadline shows the
  whole window it held.
* `host`, `kernel` -- hostname and `uname -r` of the box that ran it (g-115-13877). A lane's
  wall time belongs to a box, so a `lane_ms` figure without them cannot be attributed, and
  the start rule skips rows that name another host.
* `start_rule` -- which start rule decided the run (`_START_RULE`). A row without it was
  decided by `est_s` alone; the lane census splits its before/after on this field.
* `reserved` -- the flagged lanes this run started at once beside group A (rule 3). Their
  outcome is in `executed`, `blind` or `dropped` like any lane's; this names the ones the start
  test did NOT measure, so a verdict a reserved lane earned reads apart from one it was given.
* the CLASSIFIER (classify_shortfall) reads stored data ALONE -- a `precheck-end` row
  plus the newest `deferrable-battery-end` row -- and explains any apply where
  tail_considered > tail_executed and sweeps_dropped == 0 (the 2026-10-07T01:08:22
  shape: 53 considered, 22 executed, 0 dropped) as over-budget drops, BLIND lanes or
  unwitnessed executions. It cannot see the meter's state file: that is the point.

A SKIPPED worker report appends NOTHING (nothing ran, and the state file must stay the
reducer's to witness). A crashed `main()` path appends NOTHING either: a partial run's
half-written row would poison the next apply's changed-first comparison, and fail-open
already printed the structured report.

Fail-open: any error prints the structured report (also to stderr) and exits 0. The
battery must never block the loop -- an entry gate that can refuse entry is worse than
the drift it corrects.

Invocation: `bash core/scripts/precheck-deferrable-battery.sh [--apply] [--json]
[--only a,b] [--skip a,b] [--budget-s N] [--jobs N] [--save-dir DIR]`.
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures as _cf
import datetime as _dt
import json
import math
import os
import platform
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

import body_manners  # noqa: E402  (body_present: is this a Mind with a body, )

_METER = "aspirations-precheck-budget-meter.sh"
# Total wall budget for the lane phase. iteration-open kills a stage at 180 s; this
# leaves room for the meter calls and the report under that cap.
_BUDGET_S = 100
# Parallel read-only lanes. echo used 3, bravo 5; 4 is the middle of two measured runs.
_JOBS = 4
# A lane is not worth STARTING with less than this left: it would be killed at once. A
# slower lane needs its own `est_s` left (see `_exec_lane`).
_MIN_START_S = 3
# How many of the newest `deferrable-battery-end` rows are read to find the lanes the
# runs just before dropped over budget (): they lead this run, and a streak of
# drops is counted over these rows, so it reads at most this many runs back.
_ROTATION_ROWS = 24
# How long a whole run holds back the next one in a Mind with a body (). Its loop entry
# runs again after every compaction: 13 and 15 full entry checks in two runs of about 50 minutes
# (measured 2026-12-22), a quarter and a third of the run, most of it this tier.
_BODY_EVERY_MIN = 30
# A row with this many lanes blind at once is a box-wide stall, so a kill window in it says
# nothing about the lane: `_lane_needs` does not read it ().
_BOX_STALL_BLIND = 3
# The share of a lane's own recent finish times that must fit in the window it is given
# (): with it the lane finished in the window on 9 of its 10 recent runs.
_NEED_QUANTILE = 0.9
# A kill window is CENSORED evidence ("the lane took at least this long"), not a
# measurement: a lane killed once under contention read a window of 98-99 s against p90
# finishes of 25 s or less and was refused on that window forever (; census
# : 413 of 701 need-5 over-budget drops were kill windows, and of the 386
# with 3 s or more left, remedy B2 -- cap the kill term at 2x the lane's p90 finish --
# would have started 145, every one within its p90). So a kill window is capped at
# `_KILL_CAP_P90_FACTOR` x the lane's p90 finish when this box has a p90 (
# remedy B2): the lane gets a bounded retry on its own measured finish, and a kill that
# cannot finish is killed again at the deadline (a visible row that ends the streak).
# A lane with no p90 keeps its raw window: a window is all the evidence there is. The
# cap can never lower a need below the p90 (2x p90 >= p90), so it only ever trims a
# window that outruns what this box measured the lane finishing in.
_KILL_CAP_P90_FACTOR = 2.0
# A registry lane flagged `reserve` that has been dropped over budget since it last got a slot
# is RESERVED: it leads the pool queue and is tested on its `est_s` alone (; rule 3 of
# WHO STARTS FIRST in the module docstring). One drop is the same count that makes a lane lead
# group B, so a flagged lane waits at most one budget-bound run without a slot.
_RESERVE_AFTER = 1
# Stamped into every end row, so the rows this start rule decided can be told from the rows
# an earlier one decided (the census splits its before/after on this field). Bump it when the
# order or the test changes: `measured-need-1` ordered group B heaviest need first behind the
# streak lead, `measured-need-2` cheapest need first (), `measured-need-3` also
# starts a reserved lane at once beside group A on its `est_s` alone (),
# `measured-need-4` the same with stalled-goal-ratchet no longer reserved (, unit 3),
# `measured-need-5` starts EVERY group B lane at once beside group A, not after it (rule 4,
# , option 2 of ); a row with no value predates the field and is from the
# `est_s`-only rule.
_START_RULE = "measured-need-5"
# Bytes of one lane's stdout the battery will PARSE. hardcoded-scope-audit's body measured
# 398 KB here (144 KB in the digest's day, 300 KB overflowed a hand-runner's capture), so
# the cap sits well above the largest measured lane; a lane over it is BLIND with the cause
# named, never read as empty. Only a projection or a short excerpt enters the report.
_OUT_CAP = 4_000_000
_SIG_CHARS = 160
_EXCERPT_CHARS = 400
_IDS_SHOWN = 8


# Why a lane is held in a Mind with a body: it asks how the framework's own files are written (three of
# them read the world's script or convention folder beside those). They are the same on every such Mind,
# which can repair none of them, and the Minds that develop the framework run the lane. A lane that reads
# the Mind's own goals, notes or logs is never held for this ().
_BODY_HOLD = ("held in a Mind with a body: it checks the framework's own source, which the Minds "
              "that develop the framework check")


# --- the registry -----------------------------------------------------------
# INLINE ON PURPOSE, same reasoning as the sibling batteries: one consumer, so a
# registry module would be the single-use abstraction implementation-discipline.md
# rule 3 forbids. `name` is the tier-table sweep name -- it is the coverage key AND
# the meter's `sweep_tier()` key, which is why it is never derived from the script.
#
#   group      "A" sequential in protocol order (state-changing lanes), "B" parallel
#              read-only audits: lanes dropped in the runs just before lead, then
#              cheapest-first by need (`est_s` at least)
#   args       the invocation WITHOUT any apply flag
#   apply_args appended only in --apply mode (a lane with none runs identically in both)
#   dry_args   appended only OUTSIDE --apply: the lane's own non-recording flag. A
#              ratchet's plain run RECORDS a baseline in meta/audit-baselines.yaml, so
#              a dry battery run must not give it the plain form
#   apply_only the lane has NO non-recording form (measured: its script has no
#              --dry-run), so outside --apply it is HELD rather than silently recording
#   timeout    hard per-lane cap, further clamped to the remaining budget
#   est_s      measured wall seconds with four lanes running together, on one box (name its
#              hostname and `uname -r` beside the figure). It is the FLOOR of the time a lane
#              needs left to be STARTED at all: `_lane_needs` raises it to what the box's own
#              recent runs measured (). The need orders group B (cheapest first,
#              after the rotation)
#   hold       the lane is registered and named but NOT run; the reason is printed
#   body_hold  held only in a Mind with a body (body_manners.body_present): the lane reads the
#              framework's own source, which such a Mind does not develop
#   reserve    group B only: once the lane has been dropped over budget since it last got a slot
#              (`_RESERVE_AFTER`) it leads the pool queue and is tested against `est_s` alone,
#              not against the need this box measured. That measured need can exceed the whole
#              budget, and it can only be refreshed by a run (). Set it for a lane
#              measured that way, not by default
#   covers     tier-table rows this lane accounts for when it is not 1:1 (cadence)
#
# est_s PROVENANCE (). Measured 2026-10-28 on one fleet box (its hostname is in that
# goal's progress note; `uname -r` 6.8.0-142-generic, 20 CPUs, load average 9-14): four lanes
# at once through `_run_script`, two runs. est_s is the larger of the two, rounded up to 5:
# dropped-field-audit 67.3 s and 57.9 s (54.6 s solo), displaced-id-audit 51.7 s and 46.7 s,
# stalled-goal-ratchet --dry-run 21.4 s and 19.3 s (23.8 s solo). Other boxes read slower (the
# module docstring's 141 s and 56 s are foxtrot's), so on them a lane near its est_s can still
# be killed BLIND. Not measured, est_s unchanged: domain-term-ratchet (apply-only, no
# non-recording form) and recurring-precondition-sweep's apply form (its --dry-run form took
# 0.3 s and 0.2 s).
#
# : five lanes still at the default 3 s were not quick. Their est_s is the 90th
# percentile of the wall time they took in the runs where they FINISHED, rounded up to 5, from
# the 41 apply rows carrying `lane_ms` in alpha's precheck-drops log, 2026-10-29T06:07 to
# 2026-11-02T01:50, measured on one fleet box (its hostname is in 's progress note;
# `uname -r` 6.8.0-142-generic; the rows predate the `host` field, and that box's only alpha
# session directory since 09-27 spans the window), the lanes running four at a time as the
# battery runs them: hand-command-audit 25.2 s (13
# finishes, 10 deadline kills), goal-field-census-ratchet 15.4 s (18), tree-last-updated-drift-check
# 7.0 s (19), role-multiplier-coverage-audit 7.9 s (21), blocked-signal-resolution-check 4.7 s (24).
# The figure is a FLOOR for a box with no history: `_lane_needs` raises a lane's need to what its
# own recent runs on THIS box measured, so a slower box is not trusted to match these.
#
# : the three slowest lanes after their own code was fixed, and why est_s stayed.
# One box (its hostname is in this goal's outcome note; `uname -r` 6.8.0-142-generic, 20 CPUs),
# 2026-11-10, each lane alone.
# dropped-field-audit 7.3 s against 57.9 s before (898 files, in-process; an unused whole-tree
# walk per `.get` call), 17.9 and 20.0 s at load 38-43. displaced-id-audit 23.6 s at load 13
# against 56.2 and 63.2 s before (its id alternation became a trie), 37.6 s at load 36.
# stalled-goal-ratchet --dry-run 16.2 s at load 7, 44.0 s at load 43 (92-96% of it is the
# selector's `blocked` call, unchanged). Four lanes at once, two runs, at load 34-42 -- NOT the
# 9-14 of : dropped-field-audit 27.3 and 30.0 s, displaced-id-audit 53.0 and 58.8 s,
# stalled-goal-ratchet 70.1 and 54.3 s, hand-command-audit 17.7 and 16.8 s. est_s did not move:
# displaced-id-audit already read 7% over its 55 s floor there, and a floor under what a loaded
# box measures turns a load spike into a deadline kill that `_lane_needs` then keeps as the
# lane's need. defer-drift-check (group A) no longer runs `selector_skip` probes: 111.7 s before
# (94.9 of 101.0 profiled seconds in three command probes), 7.2 s after at load 34.
# The first reading after that code reached the reducer found the three lanes dark anyway
# ( progress note, block u2): group B was left 21 to 71 s in the five budget-bound
# runs read, against needs of 30 to 70 s, and the needs the start test read were figures from
# before the fix. The first two are flagged `reserve`, which starts them beside group A (rule 3);
# stalled-goal-ratchet is not (see RESERVED START in the module docstring).
def _lane(name, phase, script, *args, group="B", timeout=120, est_s=3,
          apply_args=(), dry_args=(), apply_only=False, hold=None, covers=None,
          meter=True, reserve=False, body_hold=None):
    return {
        "name": name, "phase": phase, "script": script, "args": tuple(args),
        "group": group, "timeout": timeout, "est_s": est_s,
        "apply_args": tuple(apply_args), "dry_args": tuple(dry_args),
        "apply_only": apply_only, "hold": hold, "body_hold": body_hold,
        "covers": tuple(covers) if covers else (name,),
        "meter_name": name if meter else None,
        "reserve": reserve,
    }


LANES = (
    # --- group A: state lanes, protocol order -----------------------------------
    # guard-4033: dispatched DRY. See the module docstring.
    _lane("parent-supersession-sweep", "0.5b.6", "parent-supersession-sweep.sh",
          "--max-age-hours", "24", "--min-siblings", "2", group="A"),
    _lane("unblock-parent-status-sweep", "0.5b.7", "unblock-parent-status-sweep.sh",
          group="A"),
    _lane("routing-audit-target-status-sweep", "0.5b.8",
          "routing-audit-target-status-sweep.sh", group="A"),
    _lane("credential-defer-recheck", "0.5b.9", "credential-defer-recheck.sh",
          group="A", apply_args=("--apply",)),
    _lane("defer-drift-check", "0.5b.10", "defer-drift-check.sh", "--output", "json",
          group="A", apply_args=("--apply",)),
    _lane("reason-less-blocked-check", "0.5b.11", "reason-less-blocked-check.sh",
          "--output", "json", group="A", apply_args=("--apply",)),
    # The cadence battery owns its own seven-ritual registry and its own stateful
    # consecutive-FIRE counters, so it is ONE lane here that accounts for the seven
    # tier-table rows. It deliberately does not read the meter (its checks are cheap;
    # the meter gates the expensive SKILL invocation at dispatch time). --no-count is
    # the lane's dry_args (): a report-only pass must not advance the
    # consecutive-FIRE counters, so it is appended OUTSIDE --apply only.
    _lane("cadence-battery", "0.5e", "precheck-cadence-battery.sh", "--json", group="A",
          meter=False, dry_args=("--no-count",),
          covers=("fresh-eyes-cadence", "fresh-eyes-program-cadence",
                  "fresh-eyes-tree-cadence", "strategic-scan-cadence",
                  "felt-sense-cadence", "curriculum-cadence", "evolution-cadence")),
    # self-acting board posts only under --apply, like the apply flag of its siblings
    _lane("l1-skew-cadence", "0.5g", "l1-skew-check.sh", "--cadence", group="A",
          apply_args=("--post-board",)),
    _lane("scar-tissue-cadence", "0.5g.5", "scar-tissue-check.sh", "--cadence",
          group="A", apply_args=("--post-board",)),
    _lane("completed-not-closed-cadence", "0.5g.6", "completed-not-closed-triage.sh",
          "--cadence", group="A", apply_args=("--post-board",)),
    # --- group B: read-only audits, parallel -------------------------------------
    _lane("blocked-signal-resolution-check", "0.5b.12",
          "blocked-signal-resolution-check.sh", "--post-routing", "--output", "json",
          est_s=5),
    # --post-routing (item 329): the shared breadcrumb + cooldown of 0.5b.12 for each
    # hit another agent owns. A board post, so only under --apply, like --post-board.
    _lane("reclaim-defer-audit", "0.5b.13", "audit-deferred-defers.sh", "--output", "json",
          apply_args=("--post-routing",)),
    _lane("reclaim-user-participant-audit", "0.5b.14", "audit-user-to-agent.sh",
          "--output", "json"),
    _lane("human-blocked-defer-join", "0.5b.15", "human-blocked-defer-join.sh",
          "--output", "json", apply_args=("--post-routing",)),
    _lane("dependency-cycle-check", "0.5b.16", "dependency-cycle-check.sh",
          "--output", "json", apply_args=("--post-routing",)),
    _lane("hypothesis-terminal-goal-check", "0.5b.17", "hypothesis-terminal-goal-check.sh",
          "--output", "json", apply_args=("--post-routing",)),
    _lane("locus-sweep", "0.5b.18", "locus-sweep.sh", "--output", "json",
          apply_args=("--post-routing",)),
    _lane("self-blocked-defer-sweep", "0.5b.19", "self-blocked-defer-sweep.py", "--json"),
    _lane("phantom-goal-audit", "0.5b.20", "phantom-goal-audit.py", "audit"),
    _lane("hardcoded-scope-audit", "0.5b.21", "hardcoded-scope-audit.py", "--json",
          body_hold=_BODY_HOLD),
    _lane("closed-against-own-note-check", "0.5b.22", "closed-against-own-note-check.sh",
          "--min-confidence", "high"),
    # --apply releases only rows the lane marks RELEASABLE, each re-read first
    # (claim take-back change 2: a dead holder's claim comes back from ANY agent).
    _lane("abandoned-claim-check", "0.5b.23", "abandoned-claim-check.sh",
          apply_args=("--apply", "--post-routing")),
    _lane("detector-audit-resolution-sweep", "0.5b.24",
          "detector-audit-resolution-sweep.sh", "--output", "json", group="A",
          apply_args=("--apply",),
          hold="held: not yet dispatched by iteration-open (g-115-13452); the table "
               "Invocation is the manual path"),
    # est_s was a placeholder (: "Not measured, est_s unchanged"). Its `--dry-run`
    # form measured 0.2 and 0.3 s on the fleet box (); on a peer box it measured 1.28 s
    # and 12.93 s across two loads (). est_s is a FLOOR for a box with no history,
    # so it is set above the slowest measured form (12.93 s -> 13), not below it: a floor under
    # what a loaded box measures turns a load spike into a deadline kill that `_lane_needs`
    # then keeps as the lane's need (). The old 25 s refused this 1 s lane on a
    # figure ~20x its runtime ( progress note: dropped 14 runs in a row).
    _lane("recurring-precondition-sweep", "0.5c", "recurring-precondition-sweep.py",
          timeout=120, est_s=13, dry_args=("--dry-run",)),
    _lane("health-regression-cadence", "0.5h", "health-regression-check.sh", "--json"),
    _lane("check-stderr-json-merge", "0.5k.1", "check-stderr-json-merge.py",
          body_hold=_BODY_HOLD),
    _lane("check-uncommitted-edits-log-freshness", "0.5k.2",
          "check-uncommitted-edits-log-freshness.py"),
    _lane("role-multiplier-coverage-audit", "0.5k.3", "role-multiplier-coverage-audit.py",
          est_s=10),
    _lane("verify-rb-type-parity", "0.5k.4", "verify-rb-type-parity.py",
          body_hold=_BODY_HOLD),
    _lane("hand-command-audit", "0.5k.5", "hand-command-audit.py", est_s=30),
    _lane("check-agents-parent-dir-sync", "0.5k.6", "check-agents-parent-dir-sync.py",
          body_hold=_BODY_HOLD),
    _lane("fromisoformat-idiom-guard", "0.5k.7", "fromisoformat-idiom-guard.py",
          body_hold=_BODY_HOLD),
    _lane("hook-slot-contract-check", "0.5k.8", "hook-slot-contract-check.py",
          body_hold=_BODY_HOLD),
    _lane("narrative-clobber-audit", "0.5k.9", "narrative-clobber-audit.py",
          timeout=90, est_s=10),
    _lane("guardrail-pair-audit", "0.5k.10", "guardrail-pair-audit.sh",
          timeout=90, est_s=12),
    _lane("dropped-field-audit", "0.5k.11", "dropped-field-audit.py",
          timeout=170, est_s=70, reserve=True, body_hold=_BODY_HOLD),
    _lane("unchecked-write-ratchet", "0.5k.12", "unchecked-write-ratchet.sh",
          apply_only=True, body_hold=_BODY_HOLD),
    _lane("tree-last-updated-drift-check", "0.5k.13", "tree-last-updated-drift-check.py",
          est_s=10),
    _lane("goal-field-census-ratchet", "0.5k.14", "goal-field-census-ratchet.sh",
          est_s=20, dry_args=("--dry-run",)),
    _lane("check-tests-no-live-agent-wm", "0.5k.15", "check-tests-no-live-agent-wm.py",
          timeout=90, est_s=15, body_hold=_BODY_HOLD),
    _lane("embedded-python-audit", "0.5k.16", "embedded-python-audit.py",
          body_hold=_BODY_HOLD),
    _lane("tree-adjudication-scan", "0.5k.17", "tree-adjudication-scan.py"),
    # The lane keeps its name, and so its tier-table row, but runs the baseline RATCHET over a
    # cached audit reading (): the audit itself took 2 to 8 minutes under load and was
    # killed at the whole 100 s budget in 30% of its starts (, ), and it
    # re-fired on every box for a standing reading. The audit refreshes detached; this reads a cache.
    _lane("displaced-id-audit", "0.5k.18", "displaced-id-ratchet.py", timeout=100, est_s=3,
          reserve=True),
    # Held for its cadence, not for a goal. The sweep reads every clone on the box and lists
    # each repo's PRs, and has no due-check of its own, so un-held it would run at every
    # iteration open that has room for it. Its cadence lives elsewhere (): the world
    # jobs tick starts it once a week on each box where a world has turned on its entry in
    # core/config/core-tick-jobs.yaml, from the reducer's close and from every worker's pass,
    # so a box that runs no reducer gets it too and a battery dropped under load cannot
    # starve it. Cost, for whoever un-holds this lane: est_s here is 60; one run with fetch
    # took 102 s on a Linux box (73 repos, 146 forge calls), a run on a Windows desktop 10 min
    # 38 s (2026-12-14, 83 clones, no fetch, a second run beside it), and this battery has
    # 100 s for all its lanes. The first reason for the hold, one report file name shared by
    # every box (), ended when the file took the box's name.
    _lane("repo-hygiene-sweep", "0.5k.19", "repo-hygiene-sweep.sh", est_s=60,
          hold="held: it has no due-check, so un-held it would run at every iteration open; "
               "the world jobs tick runs it weekly where a world turns on its entry in "
               "core/config/core-tick-jobs.yaml (g-306-710); the table Invocation is "
               "the manual path"),
    _lane("stalled-goal-ratchet", "0.5k.20", "stalled-goal-ratchet.sh",
          timeout=150, est_s=25, dry_args=("--dry-run",),
          hold="held: its reading is the tick's, stalled-goal-ratchet-tick.sh, which "
               "iteration-close.sh calls (g-115-12860); the table Invocation is the manual path"),
    _lane("domain-term-ratchet", "0.5k.21", "domain-term-ratchet.sh",
          timeout=150, est_s=60, apply_only=True, body_hold=_BODY_HOLD),
    _lane("domain-leak-marker-ratchet", "0.5k.22", "domain-leak-marker-ratchet.sh",
          timeout=60, est_s=2, apply_only=True, body_hold=_BODY_HOLD),
    _lane("domain-leak-hostname-ratchet", "0.5k.23", "domain-leak-hostname-ratchet.sh",
          timeout=240, est_s=12, apply_only=True, body_hold=_BODY_HOLD),
    _lane("override-text-goal-id-check", "0.5k.24", "override-text-goal-id-check.py", "--json",
          est_s=4, body_hold=_BODY_HOLD),
)

# Per-lane finding specs, kept apart from the invocation registry so adding a spec is a
# one-line data edit. Every entry below was read off the lane's REAL output in the
# 2026-10-06 survey (a fleet box), not guessed from its name. Keys (all optional):
#   counts  int key, >0 is a finding        lists  list OR dict key, non-empty is a finding
#   ids     list key, non-empty is a finding AND the first ids are printed
#   false   bool key, FALSE is a finding    true   bool key, TRUE is a finding
#   zero    int key that must be >0 for the lane to have read anything (0 / absent = finding)
#   text    regexes over stdout+stderr; a matching line is a finding
#   rcs     return codes that ARE a finding (not a failure to run)
#   ok_rcs  extra return codes that are a clean no-op (documented, e.g. a silent noop)
#   project JSON keys kept for the signature (the raw body is far too large to carry)
#   census  the lane reports a population and has no finding semantics of its own
# Counts and lists accept a dotted path into a nested dict ("by_category.c").
# A lane with NO entry is reported under `uninterpreted`, never as clean.
#
# STANDING FINDINGS ARE EXPECTED. A lane whose finding is a standing population (e.g.
# reclaim-user-participant-audit's lanes) reports it every iteration until delta-against-
# the-last-reading lands (the follow-up this goal's progress note names: persist the
# last per-lane signature and print CHANGED rows first). One line per lane is still the
# 25,000-token reading it replaces.
_FINDS: dict = {
    # --- JSON lanes ---------------------------------------------------------------
    "blocked-signal-resolution-check": {
        "counts": ("all_resolved_count",),
        "lists": ("all_resolved", "disagreement", "dangling_ref", "undecidable",
                  "naive_would_unblock", "pq_unreadable_agents", "archive_read_failed"),
        "true": ("archive_degraded", "routing_cooldown_degraded"),
        "false": ("pq_corpus_complete",)},
    # rc=1 means "flagged sites found" (the script returns 1 if flagged else 0), so a
    # real positive must read as a FINDING, not BLIND: without an rcs entry the spec's
    # clean set is just (0,), _judge reports "unexpected rc=1", the lane's streak ends
    # and the kill window drops it ().
    "check-stderr-json-merge": {"lists": ("flagged",), "rcs": (1,)},
    # blockers_*: the expired credentials-required blocker_ref population ().
    # blockers_unprobeable is left out on purpose: a ref naming no probeable key keeps today's
    # clock behaviour, and counting it would put a standing, unactionable find in every sweep.
    "credential-defer-recheck": {"counts": ("cleared", "skipped_probe_fail", "blockers_cleared",
                                            "blockers_restamped", "blockers_probe_error",
                                            "blockers_write_failed", "blockers_board_failed"),
                                 "lists": ("would_clear", "would_clear_blockers",
                                           "would_restamp_blockers")},
    "defer-drift-check": {"counts": ("drift_count",), "lists": ("drifted", "uncovered_ids")},
    "dependency-cycle-check": {"counts": ("cycles_found", "dangling_count"),
                               "lists": ("cycles", "dangling_edges"),
                               "true": ("archive_degraded",)},
    "hardcoded-scope-audit": {
        # The digest's own projection: without `source _paths.sh` the world half of the
        # corpus is dropped and the verdict is SCANNED_PARTIAL (counts are a FLOOR).
        "zero": ("files_scanned",), "lists": ("roots_skipped",),
        "counts": ("tier_counts.active-scope",),
        "project": ("verdict", "files_scanned", "roots_skipped", "tier_counts")},
    "health-regression-cadence": {"true": ("tripped",)},
    "human-blocked-defer-join": {"counts": ("deterministic_count",),
                                 "lists": ("shared_premise_clusters", "errors")},
    "hypothesis-terminal-goal-check": {
        "counts": ("terminal_count",),
        "lists": ("hypothesis_terminal", "hypothesis_dangling", "stage_conflicts",
                  "pipeline_read_failed", "goal_read_failed"),
        "true": ("degraded",)},
    "locus-sweep": {"census": True},
    # rc=1 = a filer's fixed override text names a goal id (guard-7472).
    "override-text-goal-id-check": {
        "lists": ("findings", "roots_skipped"), "zero": ("sites",), "rcs": (1,),
        "project": ("verdict", "sites", "findings", "roots_skipped")},
    "parent-supersession-sweep": {"lists": ("candidates",)},
    "phantom-goal-audit": {"counts": ("live_phantoms",), "lists": ("flags", "phantoms"),
                           "false": ("schema_verified",)},
    "reason-less-blocked-check": {"counts": ("reason_less_count",),
                                  "lists": ("reason_less", "uncovered_ids")},
    # category c is "the actionable finding" in the lane's own words; unknown is a lane
    # that could not classify a defer. A stale-structured defer is category b, so it
    # counts by its own key: before it, lane B's body loaded for one only beside a c row.
    "reclaim-defer-audit": {"counts": ("by_category.c", "by_category.unknown",
                                       "stale_structured_count")},
    # `actionable` / `candidates` are the lanes' own "work waiting" counters; the rest of
    # each lane dict is bookkeeping that is non-empty every iteration.
    "reclaim-user-participant-audit": {
        "counts": ("drop_lane.actionable", "promote_lane.candidates"),
        "lists": ("promote_lane.reclassified", "promote_lane.errors")},
    "routing-audit-target-status-sweep": {"lists": ("candidates",)},
    "self-blocked-defer-sweep": {"lists": ("self_blocked_candidates",)},
    # The exclusion list the tree-confidence calibration sweep consumes (the script's own
    # docstring, ): a non-empty `adjudicated` is the steady state, not a defect.
    # `project` keeps the JSON parse, so a garbled body is BLIND rather than clean.
    "tree-adjudication-scan": {"census": True, "project": ("count",)},
    "tree-last-updated-drift-check": {"counts": ("desynced", "index_ahead", "index_stale"),
                                      "lists": ("errors",)},
    "unblock-parent-status-sweep": {"lists": ("candidates",),
                                    "true": ("archive_degraded",)},
    # --- text lanes -----------------------------------------------------------------
    # RELEASABLE is the no-row class; DEAD-HOLDER () is a row that outlives its
    # holder, report-only. A `hold` line is neither: the claim is accounted for.
    "abandoned-claim-check": {"text": (r"^\s*(?:RELEASABLE|DEAD-HOLDER) ",)},
    "check-agents-parent-dir-sync": {"rcs": (1,)},
    "check-tests-no-live-agent-wm": {"rcs": (1,)},
    "check-uncommitted-edits-log-freshness": {"rcs": (1,)},
    "closed-against-own-note-check": {"text": (r"flagged\(>=high\)=[1-9]",)},
    "completed-not-closed-cadence": {"text": (r"^\s*\[cnc-triage\](?!.*noop)",)},
    # The ratchet exits 0 whatever it finds (1 only under VERIFY_LEARNING_DRIFT_HARD_GATE, 2 on
    # error), so the verdict is in the TEXT. SKIPPED (no cached reading yet) is not clean, and
    # neither is HELD (a reading the ratchet would not let set the floor, ).
    "displaced-id-audit": {"text": (r"\] (?:REGRESSED|SKIPPED|ERROR|HELD):",), "rcs": (1, 2)},
    # Same exit-0 contract as the marker ratchet below. SKIPPED means the gate could not vouch
    # for its reading (no MEASURED or SCOPE evidence) and nothing was recorded: not clean.
    "domain-leak-hostname-ratchet": {"text": (r"\] (?:REGRESSED|SKIPPED|ERROR):",), "rcs": (1,)},
    # Exits 0 whatever it finds (rc=1 only under VERIFY_LEARNING_DRIFT_HARD_GATE), so the
    # verdict is in the TEXT. SKIPPED (the census could not read its population) and ERROR
    # (the baseline write failed) mean nothing was measured or recorded: not clean.
    "domain-leak-marker-ratchet": {"text": (r"\] (?:REGRESSED|SKIPPED|ERROR):",), "rcs": (1,)},
    "domain-term-ratchet": {"text": (r"(?i)regress",), "rcs": (1,)},
    "dropped-field-audit": {"text": (r"\blive=[1-9]", r"unparseable=[1-9]",
                                     r"unreadable=[1-9]")},
    "embedded-python-audit": {"rcs": (1,)},
    "fromisoformat-idiom-guard": {"rcs": (1,)},
    "goal-field-census-ratchet": {"text": (r"(?i)regress",), "rcs": (1,)},
    # : fire on the audit's NOVEL field, not on findings_total. The
    # findings>0 key fired on every iteration for a fully-adjudicated slate
    # (findings=14 novel=0 adjudicated=14) -- a vacuous finding per guard-5655.
    # The matched line keeps findings visible in the lane note.
    "guardrail-pair-audit": {"text": (r"novel=[1-9]",)},
    "hand-command-audit": {"text": (r"handed to the user: [1-9]",)},
    "hook-slot-contract-check": {"rcs": (1,)},
    # a silent rc=1 / zero-output exit is this lane's documented noop; any output is a fire
    "l1-skew-cadence": {"text": (r"\S",), "ok_rcs": (1,)},
    "narrative-clobber-audit": {"text": (r"CLOBBERED=[1-9]",), "rcs": (1,)},
    "recurring-precondition-sweep": {"text": (r"skipped_on_error=[1-9]",)},
    # the script's own contract is 0 OK / 2 MISSING / 1 ERROR (its header): MISSING is
    # the finding, and an ERROR (a config it could not read) is a lane that did not
    # run, so it falls through to `unexpected rc` BLIND. The generic `(1,)` had the
    # two backwards (: a real MISSING printed as BLIND).
    "role-multiplier-coverage-audit": {"rcs": (2,)},
    "scar-tissue-cadence": {"text": (r"^\s*\[scar-tissue-check\](?!.*noop)",)},
    "stalled-goal-ratchet": {"text": (r"(?i)regress",), "rcs": (1,)},
    "unchecked-write-ratchet": {"text": (r"(?i)regress",), "rcs": (1,)},
    "verify-rb-type-parity": {"rcs": (1,)},
}


# --- fingerprints () -----------------------------------------------------------
# Rationale (WHY these lanes' fingerprint rules): core/config/rationale/iteration-open-ledger.md
# `_judge` hands every finding a content fingerprint (`_lane_fp`, over `_fp_basis`), so
# iteration-open can dispose it by name and print it as one UNCHANGED line while its content
# holds. The rule for every entry here: a fingerprint key must define the finding, not the scan.
# A lane's clocks (finding_ledger.VOLATILE_KEYS) and the size of a population its output does
# not list stay out; nothing else does. A key kept wrongly reopens a collapsed finding early
# (noisy, safe); a key dropped wrongly hides a change (unsafe), so an entry names only what was
# MEASURED to move (two dry passes started 8 minutes apart on one box, 2026-11-16) or what the
# lane's own output labels a counter. A lane with no entry is fingerprinted whole. Keys, all
# optional:
#   fp_ignore  key names left out at every depth of a JSON payload
#   fp_view    a function from the lane's payload to the part that defines its finding; a shape it
#              does not recognise comes back whole. A text lane's payload is {"rc", "text"}
def _text_view(keep=(), strip=()):
    """An `fp_view` for a text lane. `strip` regexes are cut out of every line (a counter or an
    age inside a line that otherwise defines the finding), and runs of whitespace collapse so a
    cut leaves no seam. `keep` regexes narrow the report to the lines they match, for a lane whose
    report lists its standing population beside the finding and whose matching lines carry the
    finding's members; a report none of them matches comes back whole."""
    def view(payload):
        if not isinstance(payload, dict) or not isinstance(payload.get("text"), str):
            return payload
        lines = payload["text"].splitlines()
        if keep:
            lines = [ln for ln in lines if any(re.search(rx, ln) for rx in keep)] or lines
        cut = []
        for ln in lines:
            for rx in strip:
                ln = re.sub(rx, "", ln)
            ln = " ".join(ln.split())
            if ln:
                cut.append(ln)
        return {"rc": payload.get("rc"), "text": "\n".join(cut)}
    return view


def _reclaim_defer_view(payload):
    """reclaim-defer-audit lists every deferred goal beside its category counts, and its finding
    reads only category c, unknown and `stale_structured_count` (`_FINDS`). The a and b population
    moves whenever a goal is deferred or resumed, so it stays out; any other category, a record with
    none, and the top-level stale count stay in."""
    if not isinstance(payload, dict) or not isinstance(payload.get("records"), list):
        return payload
    by = payload.get("by_category")
    out = {k: v for k, v in payload.items() if k not in ("total", "by_category", "records")}
    out["by_category"] = ({k: v for k, v in by.items() if k not in ("a", "b")}
                          if isinstance(by, dict) else by)
    out["records"] = [r for r in payload["records"]
                      if not (isinstance(r, dict) and r.get("category") in ("a", "b"))]
    return out


def _scope_audit_view(payload):
    """hardcoded-scope-audit lists every literal it examined (913 on the measured run, each with
    a line number) beside its verdict, and its finding reads the skipped roots, whether it read
    any file and the active-scope tier (`_FINDS`). The other tiers' literals and the number of
    files scanned move with every edit to the corpus, so what stays is the verdict, the roots and
    the active-scope literals by file and text."""
    if not isinstance(payload, dict) or not isinstance(payload.get("findings"), list):
        return payload
    tiers = payload.get("tier_counts")
    return {
        "verdict": payload.get("verdict"),
        "read_nothing": not payload.get("files_scanned"),
        "roots": payload.get("roots"),
        "roots_skipped": payload.get("roots_skipped"),
        "active_scope": [[f.get("file"), f.get("literal")] for f in payload["findings"]
                         if isinstance(f, dict) and f.get("tier") == "active-scope"],
        "active_scope_count": tiers.get("active-scope") if isinstance(tiers, dict) else tiers,
    }


_FP: dict = {
    # --- JSON lanes ---------------------------------------------------------------
    # `scanned` is the size of the population read; `hours_past` is an age and grows with the
    # clock (the member that crossed the line stays in `drifted`). Read in ONE pass (the second
    # was blind), so declared from the payload's shape and the sibling lane's measured `scanned`.
    # The three audits_* / retire_skipped keys count open audits, which move while the
    # drift does not (); a retirement or a refusal stays in the fingerprint.
    "defer-drift-check": {"fp_ignore": ("scanned", "hours_past", "audits_moot",
                                        "audits_kept", "retire_skipped")},
    "reason-less-blocked-check": {"fp_ignore": ("scanned",)},       # `scanned` moved 5153 -> 5155
    "reclaim-defer-audit": {"fp_ignore": ("scanned_at",),           # a clock; moved between passes
                            "fp_view": _reclaim_defer_view},
    "hardcoded-scope-audit": {"fp_view": _scope_audit_view},
    # `details` traces EVERY blocked goal examined and its parent's status; the finding reads
    # `candidates` and `archive_degraded`, which stay. `parent_status` and `reason` inside
    # `details` moved between passes.
    "unblock-parent-status-sweep": {"fp_ignore": ("scanned", "eligible", "archived_ids_resolved",
                                                  "details")},
    # --- text lanes ---------------------------------------------------------------
    # The RELEASABLE / DEAD-HOLDER rows ARE the finding's members; the `hold` rows and the header
    # counters beside them churn with the fleet's claims. `age=` grows with the clock.
    "abandoned-claim-check": {"fp_view": _text_view(
        keep=_FINDS["abandoned-claim-check"]["text"], strip=(r"\bage=\d+m",))},
    # Four census lines, each a count of what was scanned (the file counts move with every test
    # added; transitive-scanned also moves with every script that comes to reach a WM write).
    # Read in ONE pass (the first dropped over budget).
    "check-tests-no-live-agent-wm": {"fp_view": _text_view(
        strip=(r"^(?:scanned|newly-scanned|transitive-scanned|shell-scanned)\b.*$",))},
    "closed-against-own-note-check": {"fp_view": _text_view(     # the header counters moved
        strip=(r"\b(?:scanned|with_note|any_marker)=\d+",))},
    "completed-not-closed-cadence": {"fp_view": _text_view(      # `scanned : N` moved 4811 -> 4809
        strip=(r"^\s*scanned\s*:.*$",))},
    # The scan sizes named in the report's first two lines (one pass), and the size of the
    # evicted-id census (): a population the report does not list, which grows with
    # every eviction of ANY goal. The census line is a labelled counter, not a measured mover.
    # The reading's age moves every run; the drift figure and the new dangling ids are the finding.
    "displaced-id-audit": {"fp_view": _text_view(
        keep=_FINDS["displaced-id-audit"]["text"],
        strip=(r"; reading [\d.]+ h old(?:, refresh started)?",))},
    # Four counters of what was read or found; `live=`, `unparseable=` and `unreadable=` are the
    # finding and stay. One pass.
    "dropped-field-audit": {"fp_view": _text_view(
        strip=(r"\b(?:files_offered|files_parsed|rebuilds_found|projections_dropped)=\d+",))},
    "guardrail-pair-audit": {"fp_view": _text_view(strip=(r"\btok=\S+",))},  # a sampled token
    # The transcript grows every turn, so its size is not a finding. One pass.
    "hand-command-audit": {"fp_view": _text_view(strip=(r"^scanned \d+ transcript.*$",))},
    # The report lists the newest narrative writes whatever their verdict; the CLOBBERED rows
    # (marked `<==`) and the CLOBBERED=N line are the finding. Unmeasured when it fires.
    "narrative-clobber-audit": {"fp_view": _text_view(keep=(r"CLOBBERED=[1-9]", r"<==\s*$"))},
    # A dry run prints the clock as the goal's new `lastAchievedAt`.
    "recurring-precondition-sweep": {"fp_view": _text_view(strip=(r"\blastAchievedAt -> \S+",))},
}


def _fp_basis(rc, body, lane_err, payload):
    """What a lane's fingerprint is taken over: its parsed JSON payload; else, for a text lane
    that prints one JSON object when it fires, that object plus any stderr; else {"rc", "text"},
    the text being exactly what the finding's regexes were matched against."""
    if payload is not None:
        return payload
    try:
        obj = json.loads(body)
    except ValueError:
        obj = None
    if isinstance(obj, dict):
        err = (lane_err or "").strip()
        return {"rc": rc, "json": obj, **({"stderr": err} if err else {})}
    return {"rc": rc, "text": body + "\n" + (lane_err or "")}


def _lane_fp(lane, basis):
    """Content fingerprint of what this lane reported, or None (). The import is
    guarded like the sibling batteries': a ledger helper that cannot load costs only the
    fingerprint, and a finding without one prints in full, as it did before the ledger existed
    (iteration-open prints how many findings carried one)."""
    try:
        import finding_ledger
        return finding_ledger.lane_fingerprint({**lane, **_FP.get(lane["name"], {})}, basis)
    except Exception:
        return None


def covered_names():
    """Every tier-table sweep name this battery accounts for (held lanes included)."""
    out = []
    for lane in LANES:
        out.extend(lane["covers"])
    return tuple(out)


# --- execution --------------------------------------------------------------
def _now_iso() -> str:
    return _dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _command(argv):
    """argv in registry form (script name first) -> the real command. `.sh` goes through
    the shared bash resolver (guard-580 / guard-581); `.py` through this interpreter."""
    script, rest = argv[0], list(argv[1:])
    if script.endswith(".py"):
        return [sys.executable, (SCRIPT_DIR / script).as_posix(), *rest]
    from _runtime_bash import bash_cmd

    return bash_cmd(SCRIPT_DIR / script, *rest)


def _run_script(argv, timeout):
    """Run one registry-form argv. Return (rc, stdout, err_or_None, stderr).

    err set == the lane could not be RUN to completion (timeout / spawn failure): a
    BLIND lane, never a clean one. On timeout the WHOLE process group is killed --
    subprocess.run's own timeout kills only the direct child, and a grandchild holding
    the pipe would then block the cleanup read past the budget this battery promises.
    stdin is /dev/null so a lane can never consume a caller's input.
    """
    kw = {"start_new_session": True} if os.name != "nt" else {}
    try:
        p = subprocess.Popen(
            _command(argv), cwd=str(PROJECT_ROOT), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            errors="replace", **kw)
    except Exception as exc:
        return None, "", f"{argv[0]}: {exc}", ""
    try:
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out, None, err
    except subprocess.TimeoutExpired:
        try:
            if os.name != "nt":
                os.killpg(p.pid, signal.SIGKILL)
            else:
                p.kill()
        except Exception:
            pass
        try:
            out, err = p.communicate(timeout=5)
        except Exception:
            out = err = ""
        return 124, out or "", f"{argv[0]}: timeout after {timeout}s", err or ""


def _is_worker_body(env=None):
    """True when this process is a worker Body -- the same BODY_ROLE signal as
    iteration-open._is_worker_body and precheck-medium-battery._is_worker_body."""
    e = env if env is not None else os.environ
    return (e.get("BODY_ROLE") or "").strip().lower() == "worker"


def _meter(action, runner, sweep=None, zone_exempt=False):
    """Call the budget meter; None means RUN (a meter that cannot be reached must never
    silently disable a lane). Called ONLY from the scheduler thread (g-115-8001)
    -- the state file is one JSON document updated read-modify-write (g-115-12183).

    `check` only. The `executed` witness goes through `_witness_executed`, which does
    NOT swallow a failed call: a swallowed witness is how a lane that ran reads as
    unwitnessed in the meter's tally (g-115-12183).

    `zone_exempt` appends `--zone-exempt` (g-115-14230): the meter skips the ZONE drop for
    this one call. A meter that ignores the flag still has its `drop` honored."""
    argv = [_METER, action] + ([sweep] if sweep else []) + (["--zone-exempt"] if zone_exempt else [])
    _res = runner(argv, 30)
    if _res[2] is not None:
        return None
    return (_res[1] or "").strip() or None


_END_EVENT = "deferrable-battery-end"


def _agent_session_dir(env=None):
    """The bound agent's session/ dir (None when unresolvable).

    The meter wrapper resolves the same dir from _paths.sh's `$AGENT_DIR`, but that
    variable is NOT exported (shell-only, _paths.sh header), so a child python cannot
    read it. This is the sanctioned twin: the MIND_AGENT_DIR override first (the
    test seam _paths.py honours), then _paths.py's bound-agent resolution -- the same
    fallback precheck-gap-check.py uses to find this very log."""
    e = env if env is not None else os.environ
    override = (e.get("MIND_AGENT_DIR") or "").strip()
    if override:
        return Path(override) / "session"
    try:
        from _paths import AGENT_DIR as _PD  # type: ignore
        if _PD:
            return Path(_PD) / "session"
    except Exception:
        pass
    return None


def _drop_log_path(env=None):
    """The fleet-synced drop log the meter and this battery share (None when
    unresolvable): `<agent>/session/precheck-drops.jsonl`, same construction as the
    meter's DROP_LOG (aspirations-precheck-budget-meter.sh)."""
    sd = _agent_session_dir(env)
    return None if sd is None else sd / "precheck-drops.jsonl"


def _state_file_path(env=None):
    """The meter's one-shot state file, same construction as the meter's
    STATE_FILE (`$AGENT_DIR/session/precheck-budget-state.json`)."""
    sd = _agent_session_dir(env)
    return None if sd is None else sd / "precheck-budget-state.json"


def _witness_executed(runner, lane_name, env=None):
    """Witness one completed lane in the meter WITHOUT swallowing the outcome.

    Returns (ok, why). The meter's `executed` arm is fail-open by design -- it exits 0
    even when it did nothing (no state file, a disabled meter, an unreadable state, a
    failed write; aspirations-precheck-budget-meter.sh `executed` arm) -- so rc alone
    cannot say the witness landed. This function verifies the LANDING, not the call:
    it reads the meter's one-shot state file and requires an appended
    `decision: executed` row for this sweep. Any missing link counts as FAILED,
    because in every case the lane ran but the meter's `tail_executed` will not carry
    it -- the shape the 2026-10-07T01:08:22 tally hid (tail_considered above
    tail_executed with sweeps_dropped 0, the shortfall unexplained).
    Scheduler-thread only, like every meter call from this battery.
    A worker Body never gets here: the battery is skipped before any lane runs."""
    argv = [_METER, "executed", lane_name]
    _res = runner(argv, 30)
    if _res[2] is not None:
        return False, f"meter call failed ({_res[2]})"
    if _res[0] != 0:
        return False, f"meter call exited rc={_res[0]}"
    sf = _state_file_path(env)
    if sf is None:
        return False, "meter state file path unresolvable -- no bound agent"
    if not sf.is_file():
        return False, ("meter state file absent -- the witness was a no-op "
                       "(the meter window was never opened or already closed)")
    try:
        state = json.loads(sf.read_text(encoding="utf-8"))
    except Exception as exc:
        return False, f"meter state file unreadable ({exc})"
    if not isinstance(state, dict) or state.get("disabled"):
        return False, "meter is disabled -- the witness was a no-op"
    landed = any(isinstance(s, dict) and s.get("sweep") == lane_name
                 and s.get("decision") == "executed"
                 for s in state.get("sweeps", []))
    if not landed:
        return False, ("meter appended no executed record for this sweep "
                       "(state unreadable or write failed inside the meter)")
    return True, ""


# --- judging one lane's result ------------------------------------------------
def _signature(payload, text):
    """One short line naming the shape of a result, so an uninterpreted lane is still a
    readable row. Scalars verbatim, containers by length."""
    if isinstance(payload, dict):
        parts = []
        for k, v in list(payload.items())[:14]:
            if isinstance(v, (bool, int, float)) or v is None:
                parts.append(f"{k}={v}")
            elif isinstance(v, str):
                if len(v) <= 24:
                    parts.append(f"{k}={v}")
            elif isinstance(v, (list, dict)):
                parts.append(f"{k}[{len(v)}]")
        return " ".join(parts)[:_SIG_CHARS]
    line = next((ln.strip() for ln in (text or "").splitlines() if ln.strip()), "")
    return line[:_SIG_CHARS]


def _dig(payload, key):
    """payload[key], where key may be a dotted path into nested dicts (None if absent)."""
    cur = payload
    for part in key.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def _spec_details(spec, payload):
    out = []
    for k in spec.get("counts", ()):
        v = _dig(payload, k)
        if isinstance(v, int) and not isinstance(v, bool) and v > 0:
            out.append(f"{k}={v}")
    for k in spec.get("lists", ()):
        v = _dig(payload, k)
        if isinstance(v, list) and v:
            out.append(f"{k}={len(v)}")
        elif isinstance(v, dict) and v:
            out.append(f"{k}={json.dumps(v, ensure_ascii=False)[:80]}")
    for k in spec.get("ids", ()):
        v = _dig(payload, k)
        if isinstance(v, list) and v:
            shown = ", ".join(str(x) for x in v[:_IDS_SHOWN])
            more = f" (+{len(v) - _IDS_SHOWN} more)" if len(v) > _IDS_SHOWN else ""
            out.append(f"{k}={len(v)}: {shown}{more}")
    for k in spec.get("false", ()):
        if _dig(payload, k) is False:
            out.append(f"{k}=False")
    for k in spec.get("true", ()):
        if _dig(payload, k) is True:
            out.append(f"{k}=True")
    # `zero`: a count that must be positive for the lane to have READ anything. Zero or
    # an ABSENT key is a read failure, not a clean census (guard-1091 / rb-245).
    for k in spec.get("zero", ()):
        v = _dig(payload, k)
        if v is None or (isinstance(v, int) and not isinstance(v, bool) and v == 0):
            out.append(f"{k}={v!r} (the lane read nothing)")
    failed = payload.get("failed")
    if isinstance(failed, list) and failed:
        out.append(f"failed={len(failed)}")
    return out


def _judge_cadence(payload):
    """The cadence battery's own report: each FIRED ritual is a finding that names the
    skill to dispatch, and an escalation is a louder one. The SKILL dispatch loop keeps
    ownership of the invocation (the battery's own design, g-115-8001)."""
    out = []
    for e in payload.get("fired") or []:
        if isinstance(e, dict):
            out.append(f"CADENCE FIRE {e.get('name')} (phase {e.get('phase')}) -> "
                       f"{e.get('dispatch')}")
    esc = payload.get("escalation")
    if isinstance(esc, dict) and esc.get("dispatch_one"):
        d = esc["dispatch_one"]
        out.append(f"CADENCE ESCALATION: {d.get('name')} starved {esc.get('threshold')}x -- "
                   f"dispatch it UNCONDITIONALLY ({d.get('dispatch')})")
    return out


def _judge(lane, res):
    """Classify one completed lane run.

    Returns {kind: 'blind'|'ok', reason|detail, fp, sig, uninterpreted, excerpt}; `fp` is the
    finding's content fingerprint, or None (no finding, a body cut at the cap, a helper that
    cannot load).
    BLIND is anything that stops us from SEEING the lane's result: it could not run, it
    exited with a code the spec does not name, or its JSON could not be read. Never
    folded into a zero (guard-1091 / guard-4093).
    """
    rc, out, err, lane_err = res["rc"], res["out"], res["err"], res["stderr"]
    spec = _FINDS.get(lane["name"], {})
    tail = (lane_err or "").strip()[-300:]
    if err is not None:
        return {"kind": "blind", "reason": err + (f" | stderr: {tail}" if tail else "")}
    # A traceback is a lane that CRASHED, whatever its rc: for the lanes whose rc=1 means
    # "violations found", a crash is byte-identical to a finding unless it is named.
    if "Traceback (most recent call last)" in (out + "\n" + (lane_err or "")):
        return {"kind": "blind", "reason": f"lane raised an exception (rc={rc}) | stderr: {tail}"}
    finding_rcs = tuple(spec.get("rcs", ()))
    clean_rcs = (0,) + tuple(spec.get("ok_rcs", ()))
    if rc not in clean_rcs and rc not in finding_rcs:
        return {"kind": "blind",
                "reason": f"unexpected rc={rc}" + (f" | stderr: {tail}" if tail else "")}

    truncated = len(out.encode("utf-8", "replace")) > _OUT_CAP
    body = out[:_OUT_CAP]
    wants_json = lane["name"] == "cadence-battery" or any(
        k in spec for k in ("counts", "lists", "ids", "false", "true", "zero", "project")) \
        or "--json" in lane["args"] \
        or ("--output" in lane["args"] and "json" in lane["args"])
    payload = None
    if wants_json:
        try:
            payload = json.loads(body)
            if not isinstance(payload, dict):
                raise ValueError(f"expected a JSON object, got {type(payload).__name__}")
        except Exception as exc:
            why = (f"output exceeded {_OUT_CAP} bytes and was truncated -- the JSON is "
                   f"unreadable, not empty" if truncated
                   else f"unparseable output (rc={rc}): {exc}")
            return {"kind": "blind",
                    "reason": why + (f" | stderr: {tail}" if tail else "")}

    detail = []
    if lane["name"] == "cadence-battery" and payload is not None:
        detail = _judge_cadence(payload)
    elif payload is not None:
        detail = _spec_details(spec, payload)
    combined = body + "\n" + (lane_err or "")
    for rx in spec.get("text", ()):
        hits = [ln.strip() for ln in combined.splitlines() if re.search(rx, ln)]
        if hits:
            detail.append(f"{len(hits)} line(s) match /{rx}/: {hits[0][:120]}")
    if rc in finding_rcs:
        first = "" if payload is not None else next(
            (ln.strip() for ln in combined.splitlines() if ln.strip()), "")
        detail.append(f"rc={rc} (a finding for this lane) {first[:120]}".rstrip())

    interpreted = bool(spec) or lane["name"] == "cadence-battery"
    # A finding is fingerprinted over what the lane reported. A body cut at the cap is only part
    # of it, so that finding prints without one rather than collapse on a prefix.
    fp = (_lane_fp(lane, _fp_basis(rc, body, lane_err, payload))
          if detail and not truncated else None)
    return {
        "kind": "ok", "detail": detail, "fp": fp,
        "sig": _signature({k: payload.get(k) for k in spec["project"]}
                          if payload is not None and spec.get("project") else payload,
                          combined),
        "uninterpreted": not interpreted,
        "excerpt": "" if payload is not None else body.strip()[:_EXCERPT_CHARS],
    }


# --- the run -------------------------------------------------------------------
def _start_need(lane, measured):
    """(whole seconds, source) a lane needs left to be STARTED (): its registry
    `est_s`, or what `_lane_needs` measured on this box ((seconds, source), or None) when
    that is more. Rounded UP: a kill window of 19.02 s needs 20 s, never the 19 it died in.
    The one number both the start test and the group B order read."""
    if measured and math.ceil(measured[0]) > lane["est_s"]:
        return math.ceil(measured[0]), measured[1]
    return lane["est_s"], "est_s"


def _exec_lane(lane, runner, apply, deadline, clock, measured=None):
    """Run one lane (thread-safe: no meter, no report mutation). Honors the deadline.

    A lane whose NEED (`_start_need`) no longer fits the time left is NOT started: it would
    be killed at the deadline and read BLIND, which a crash is byte-identical to. Dropped
    instead, the cause is named and the next run leads with it (g-115-13278)."""
    remaining = deadline - clock()
    need, src = _start_need(lane, measured)
    if remaining < max(_MIN_START_S, need):
        return {"state": "over-budget", "left_s": max(0, int(remaining)),
                "need_s": need, "need_src": src}
    argv = [lane["script"], *lane["args"],
            *(lane["apply_args"] if apply else lane["dry_args"])]
    t0 = clock()
    _res = runner(argv, max(1, min(lane["timeout"], int(remaining))))
    return {
        "state": "ran", "rc": _res[0], "out": _res[1] or "", "err": _res[2],
        "stderr": _res[3] if len(_res) > 3 else "",
        "ms": int((clock() - t0) * 1000),
    }


def _emit(report, as_json):
    if report.get("error"):
        print(f"[deferrable-battery] {report['error']}", file=sys.stderr)
    if as_json:
        print(json.dumps(report, ensure_ascii=False))
        return
    for f in report.get("findings", []):
        print(f"▸ FINDING: {f['name']} (phase {f['phase']}) {'; '.join(f['detail'])}")
    for b in report.get("blind", []):
        print(f"▸ BLIND: {b['name']} (phase {b['phase']}) — {b['reason']}")
    for d in report.get("dropped", []):
        print(f"▸ DROPPED: {d['name']} (phase {d['phase']}) — {d['reason']}")
    for h in report.get("held", []):
        print(f"▸ HELD: {h['name']} (phase {h['phase']}) — {h['reason']}")
    for u in report.get("uninterpreted", []):
        print(f"▸ UNINTERPRETED: {u['name']} (phase {u['phase']}) ran, no finding spec — "
              f"sig: {u['sig']}")
    if report.get("skipped"):
        print(f"[deferrable-battery] SKIPPED — {report['skipped']}")
        return
    # Signature diff, CHANGED FIRST (): a standing finding is a diff, not a
    # repetition. Changed lanes (new / gone / value changed) print first; unchanged
    # lanes follow as one-line rows in registry order.
    sigs = report.get("sigs") or {}
    if sigs:
        _PH = {l["name"]: l["phase"] for l in LANES}
        diff = report.get("sig_diff") or []
        prev_at = report.get("prev_checked_at")
        print(f"\nSIGNATURES ({'prev ' + prev_at if prev_at else 'first apply — no previous record'}):")
        if diff:
            print(f"  CHANGED ({len(diff)}):")
            for c in diff:
                ph = _PH.get(c["name"], "?")
                if c.get("prev") is None:
                    print(f"    + {c['name']} (phase {ph}) new — {c['now']}")
                elif c.get("now") is None:
                    print(f"    - {c['name']} (phase {ph}) gone — was: {c['prev']}")
                else:
                    print(f"    ~ {c['name']} (phase {ph}): {c['prev']} => {c['now']}")
        changed_names = {c["name"] for c in diff}
        for l in LANES:
            if l["name"] in sigs and l["name"] not in changed_names:
                print(f"    = {l['name']} (phase {l['phase']}) {sigs[l['name']]}")
    n_find = len(report.get("findings", []))
    n_reg = report.get("lanes_registered", 0)
    mode, comp = report.get("mode"), report.get("completeness")
    ran, held = len(report.get("executed", [])), len(report.get("held", []))
    tail = (f"mode={mode}, completeness={comp}, ran {ran}/{n_reg}, {held} held, "
            f"{report.get('elapsed_ms', 0) // 1000}s of {report.get('budget_s')}s budget")
    unseen = (len(report.get("blind", [])) + len(report.get("dropped", []))
              + len(report.get("uninterpreted", []))
              + sum(1 for h in report.get("held", []) if not h.get("standing")))
    if n_find == 0 and comp == "complete":
        print(f"[deferrable-battery] no findings in the {ran} lane(s) that ran ({tail})")
    elif n_find == 0:
        # guard-4093: this sentence must NOT read like "all clear".
        print(f"[deferrable-battery] NO FINDINGS REACHED — {unseen} lane(s) blind, dropped, "
              f"held or uninterpreted of {n_reg}, so this is NOT clean ({tail})")
    else:
        print(f"[deferrable-battery] {n_find} finding / {n_reg} lanes ({tail})")


# --- the persisted end record + the signature diff () -----------------
def _recent_battery_ends(drop_log, limit):
    """The newest `limit` `deferrable-battery-end` rows in the drop log, NEWEST FIRST
    ([] when there are none or the log cannot be read).

    File order is append order for this event (one writer: this battery, on the
    reducer). Corrupt lines are skipped, not fatal -- the log also carries the
    meter's rows, which are not this shape."""
    if drop_log is None or not drop_log.is_file():
        return []
    newest = collections.deque(maxlen=limit)
    try:
        with drop_log.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if isinstance(rec, dict) and rec.get("event") == _END_EVENT:
                    newest.append(rec)
    except OSError:
        return []
    return list(reversed(newest))


def _minutes_since_whole_run(rows, mode, host):
    """Minutes since this box last ran the whole tier in `mode`, or None when `rows` (as
    `_recent_battery_ends` returns them) hold no such run.

    Whole: every registered lane is accounted for in the row, so an `--only` run does not
    count. A blind or dropped lane is accounted for; a dropped one leads the next run."""
    names = {l["name"] for l in LANES}
    for row in rows:
        seen = set(row.get("executed") or [])
        for key in ("dropped", "blind", "held"):
            seen.update(d.get("name") for d in row.get(key) or [] if isinstance(d, dict))
        if (row.get("mode") == mode and row.get("host") == host and names <= seen
                and isinstance(row.get("ts"), (int, float))):
            return (time.time() * 1000 - row["ts"]) / 60000
    return None


def _drop_streaks(rows):
    """Per lane, in how many runs in a row (newest first, `rows` as `_recent_battery_ends`
    returns them) it was dropped over budget (g-115-13278).

    Only a run where the lane got a slot -- executed, or started and went BLIND -- ends
    its streak. A run that does not say the lane was dropped over budget says nothing else
    about it: a narrower `--only` run, a lane held in dry mode, a meter drop. Those are
    stepped over, so a dry run does not erase the starvation an apply left behind."""
    streak, ended = collections.Counter(), set()
    for row in rows:
        for d in row.get("dropped") or []:
            if (isinstance(d, dict) and "over budget" in str(d.get("reason", ""))
                    and d.get("name") not in ended):
                streak[d.get("name")] += 1
        ended.update(row.get("executed") or [])
        ended.update(b.get("name") for b in row.get("blind") or [] if isinstance(b, dict))
    return dict(streak)


def _lane_needs(rows, mode, host, budget=None):
    """Per lane, the (seconds, source) it needs left to be STARTED, read off this box's own
    recent runs (g-115-13877); `rows` as `_recent_battery_ends` returns them.

    Two measured terms, the larger wins. FINISH: the `_NEED_QUANTILE` of the wall time the
    lane took in the runs where it ran to completion. KILL: the longest window it held when
    a deadline killed it ("timeout after") -- it needs MORE than that, and `lane_ms` carries
    the kill latency, so `_start_need` rounds the next window up past it. A lane that went
    BLIND for any other reason (a lock error, an unexpected rc) neither finished nor ran out
    of time, so it says nothing about how long the lane takes.

    A kill in a row where `_BOX_STALL_BLIND` or more lanes read blind together is not read
    either (g-378-15913): replayed over 154 budget-bound rows
    (world/audit-reports/g-115-15445/census-20261126), skipping those kills would have
    started 151 of the 386 lanes a kill window had dropped with 3 s or more left, against
    145 for capping the kill term at 2x the lane's p90 (g-378-15913).

    Only rows of the same `mode` count (a dry form can run a cheaper command), and a row that
    names ANOTHER `host` is skipped: its figures say how long the lane takes there. A row with
    no `host` predates the field and is kept -- it came from one agent's log on its reducer.

    A row from a run given MORE time than this one is skipped too (g-115-15361) when `budget`
    (this run's) is known: its `budget_s` is above the larger of `budget` and `_BUDGET_S`. A
    widened run's slowest figures (a window held for 120 s, a finish at 150 s) are not what a
    standard run meets, yet each could hold the lane out of every standard run for the 24 rows
    it stayed in the window. Measured over five reducer logs, 2026-10-14 to 2026-11-22: a lane's
    widened-run finishes read a median 1.1x and a p90 2.2x the standard finishes around them
    (1,521 pairs), and of 15 kills past 100 s in widened runs, 13 were followed by a standard-run
    outcome for the lane and 9 of those finished (median 24 s). The `_BUDGET_S` floor keeps a
    narrower hand run reading the standard rows; a row with no `budget_s` predates the field and
    is kept."""
    reach = None if budget is None else max(budget, _BUDGET_S)
    finished, killed = collections.defaultdict(list), collections.defaultdict(list)
    for row in rows:
        if row.get("mode") != mode or row.get("host", host) != host:
            continue
        row_budget = row.get("budget_s")
        if reach is not None and isinstance(row_budget, (int, float)) and row_budget > reach:
            continue
        lane_ms = row.get("lane_ms")
        if not isinstance(lane_ms, dict):
            continue
        done = set(row.get("executed") or [])
        blind = [b for b in row.get("blind") or [] if isinstance(b, dict)]
        dead = {b.get("name") for b in blind
                if "timeout after" in str(b.get("reason", ""))}
        box_stall = len(blind) >= _BOX_STALL_BLIND
        for name, ms in lane_ms.items():
            if isinstance(ms, bool) or not isinstance(ms, (int, float)):
                continue
            if name in dead:
                if not box_stall:
                    killed[name].append(ms / 1000.0)
            elif name in done:
                finished[name].append(ms / 1000.0)
    needs = {}
    for name in set(finished) | set(killed):
        terms = []
        p90 = None
        if finished[name]:
            took = sorted(finished[name])
            p90 = took[max(0, math.ceil(_NEED_QUANTILE * len(took)) - 1)]
            terms.append((p90, f"p{round(_NEED_QUANTILE * 100)} finish"))
        if killed[name]:
            window = max(killed[name])
            # A kill window is censored evidence, not a measurement (): cap
            # it at `_KILL_CAP_P90_FACTOR` x the lane's p90 finish when this box has a
            # p90, so one kill under contention cannot keep the lane dark forever. The
            # cap can never lower the need below the p90, and a lane with no p90 keeps
            # its raw window -- a window is all the evidence there is.
            # The cap answers a stray kill. When kills outnumber finishes they are the lane's
            # normal run: 1 old finish of 1 s beside 20 kills at 120 s capped the window at
            # 2 s, and the lane was started and killed on every run until that finish left
            # the window. Then the raw window stands.
            if p90 is not None and len(finished[name]) >= len(killed[name]):
                window = min(window, p90 * _KILL_CAP_P90_FACTOR)
            terms.append((window, "kill window"))
        needs[name] = max(terms)
    return needs


def _sig_diff(prev_sigs, now_sigs):
    """Lanes whose signature changed since the previous apply, in registry order
    (added/removed lanes sorted after). `prev: None` marks a lane with no previous
    signature (first apply after this record lands), which is a CHANGE worth
    printing first, not an unchanged row."""
    prev = prev_sigs or {}
    names = [l["name"] for l in LANES if l["name"] in now_sigs or l["name"] in prev]
    names += sorted((set(now_sigs) | set(prev)) - set(names))
    return [{"name": n, "prev": prev.get(n), "now": now_sigs.get(n)}
            for n in names if prev.get(n) != now_sigs.get(n)]


def _persist_battery_end(report, env, errors):
    """Append this run's end record to the fleet-synced drop log (None-safe).

    Fail-open like everything else in this file: an unreadable/unwritable log is an
    ERROR LINE in the report, never a raised exception or a blocked loop. The record
    is the classifier's input (classify_shortfall) and the next apply's diff base, so
    it is written ONLY for a run that got to a verdict (never for a skipped worker
    report, never for a crashed main())."""
    path = _drop_log_path(env)
    if path is None:
        return None
    sigs = {r["name"]: r["sig"] for r in report["lanes"] if r.get("sig") is not None}
    rec = {
        "ts": int(time.time() * 1000),
        "event": _END_EVENT,
        "checked_at": report["checked_at"],
        "mode": report["mode"],
        "host": report.get("host"),
        "kernel": report.get("kernel"),
        "start_rule": _START_RULE,
        "reserved": report.get("reserved") or [],
        "status": report["status"],
        "completeness": report["completeness"],
        "budget_s": report.get("budget_s"),
        "elapsed_ms": report.get("elapsed_ms"),
        "executed": report["executed"],
        "executed_count": len(report["executed"]),
        "witness_failed": report["witness_failed"],
        "dropped": report["dropped"],
        "blind": report["blind"],
        "held": report["held"],
        "sigs": sigs,
        "lane_ms": {r["name"]: r["ms"] for r in report["lanes"] if "ms" in r},
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError as exc:
        errors.append(f"drop-log persist: {exc}")
    return rec


def classify_shortfall(end_row, battery_row):
    """Explain a precheck-end row from STORED DATA ALONE ( outcome 2).

    The 2026-10-07T01:08:22 shape -- tail_considered above tail_executed with
    sweeps_dropped 0 -- read as healthy for a week because the shortfall had no
    durable home. Every lane in that gap is one of three things, each pinned by a
    field this battery persists:
      * `over-budget drop` -- it asked the meter, got `run`, and the battery's own
        wall budget ran out before it started (never witnessed; in `dropped`,
        reason `over budget`);
      * `BLIND` -- it started but could not be read to a verdict (never witnessed;
        in `blind`);
      * `unwitnessed execution` -- it ran to completion and was read, but its
        `meter executed` witness failed (in `witness_failed`).
    Held lanes are NOT part of the shortfall: they never asked the meter, so they are
    in neither tail_considered nor tail_executed.

    The tail also carries the MEDIUM battery and any digest lanes, which this record
    does not cover. `battery_considered` is the battery's OWN share (executed plus
    the four unwitnessed classes). `exhausted` is the conservation identity across
    the TWO INDEPENDENTLY WRITTEN STORES -- the meter's end row and this battery's
    record: tail_considered - tail_executed must equal the number of lanes the
    battery reports as considered-but-unwitnessed (unwitnessed + blind + over-budget
    dropped + meter-decided dropped). When it does not, the remainder is the
    medium/digest side's share (or a witness the meter itself lost) -- `exhausted`
    stays False and `residual` names it, never guesses it.
    """
    out = {
        "tail_considered": None, "tail_executed": None, "sweeps_dropped": None,
        "shortfall": None,
        "over_budget_dropped": [], "blind": [], "unwitnessed": [],
        "battery_record": "absent", "battery_considered": None,
        "exhausted": False,
    }
    if not isinstance(end_row, dict):
        out["error"] = "no precheck-end row"
        return out
    tc = end_row.get("tail_considered")
    te = end_row.get("tail_executed")
    sd = end_row.get("sweeps_dropped")
    out.update(tail_considered=tc, tail_executed=te, sweeps_dropped=sd)
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in (tc, te, sd)):
        out["error"] = "the precheck-end row is missing a tail count"
        return out
    out["shortfall"] = tc - te
    if not isinstance(battery_row, dict):
        # No battery record: the deferrable stage did not persist this apply (it did
        # not run, or ran before this record existed). The shortfall is UNEXPLAINED
        # from stored data -- which is itself the verdict to surface.
        out["error"] = ("no deferrable-battery-end row for this apply -- the battery "
                        "did not run (or predates this record); the shortfall is "
                        "unexplained from stored data")
        return out
    out["battery_record"] = "present"
    over = [d["name"] for d in battery_row.get("dropped", [])
            if isinstance(d, dict) and "over budget" in str(d.get("reason", ""))]
    blind = [b["name"] for b in battery_row.get("blind", []) if isinstance(b, dict)]
    unwit = [w["name"] for w in battery_row.get("witness_failed", [])
             if isinstance(w, dict)]
    out.update(over_budget_dropped=over, blind=blind, unwitnessed=unwit)
    executed = battery_row.get("executed_count")
    if not isinstance(executed, int) or isinstance(executed, bool):
        out["error"] = "the battery record is missing executed_count"
        return out
    # The battery-side four-way split: every lane that asked the meter either
    # executed-and-witnessed, executed-without-a-witness, started-but-blind, or was
    # dropped over budget. (Meter-decided drops are the meter's `sweeps_dropped`,
    # already read from the end row; a battery record that carries any of them is
    # counted in battery_considered too, so the identity below still holds.)
    meter_dropped = sum(1 for d in battery_row.get("dropped", [])
                        if isinstance(d, dict) and "over budget" not in str(d.get("reason", "")))
    out["battery_considered"] = executed + len(unwit) + len(blind) + len(over) + meter_dropped
    # Conservation identity across the two independently written stores: the end
    # row's shortfall equals the battery's considered-but-unwitnessed count.
    out["residual"] = (tc - te) - (len(unwit) + len(blind) + len(over) + meter_dropped)
    out["exhausted"] = out["residual"] == 0
    return out


def run(as_json=False, apply=False, runner=None, only=None, skip=None, budget_s=None,
        jobs=None, save_dir=None, clock=time.monotonic, env=None) -> int:
    """Run every registered deferrable lane the meter allows; report what happened.

    runner: injectable (argv, timeout) -> (rc, stdout, err_or_None, stderr) for tests;
    it is called for lanes AND for meter calls, from worker threads for group B lanes.
    """
    runner = runner or _run_script
    budget = _BUDGET_S if budget_s is None else budget_s
    n_jobs = max(1, _JOBS if jobs is None else jobs)
    report = {
        "checked_at": _now_iso(), "mode": "apply" if apply else "dry_run",
        "lanes_registered": len(LANES), "budget_s": budget, "jobs": n_jobs,
        "host": platform.node(), "kernel": platform.release(),
        "findings": [], "blind": [], "dropped": [], "held": [], "uninterpreted": [],
        "executed": [], "reserved": [], "lanes": [], "witness_failed": [], "sigs": {},
        "sig_diff": None,
    }
    if _is_worker_body(env):
        report["skipped"] = ("worker Body — the deferrable tier is reducer-side (its apply "
                             "forms mutate shared reclaim state and the meter state file "
                             "is agent-wide). Nothing ran; this is NOT a clean report.")
        report["completeness"], report["status"] = "partial", "clean"
        _emit(report, as_json)
        return 0

    errors = []
    # The earlier runs' end rows are read BEFORE the clock starts, so the read is not
    # charged to the lane budget: they are the signature diff's base AND the rotation's input.
    recent = _recent_battery_ends(_drop_log_path(env), _ROTATION_ROWS)
    if not only and not skip and body_manners.body_present():
        ago = _minutes_since_whole_run(recent, report["mode"], report["host"])
        if ago is not None and 0 <= ago < _BODY_EVERY_MIN:
            # No end row is written, so a skip does not push the next run back.
            report["skipped"] = (f"it last ran {ago:.0f} min ago, and in a Mind with a body it runs "
                                 f"at most every {_BODY_EVERY_MIN} min. Nothing ran; this is NOT a "
                                 "clean report.")
            report["completeness"], report["status"] = "partial", "clean"
            _emit(report, as_json)
            return 0
    streaks = _drop_streaks(recent)
    needs = _lane_needs(recent, report["mode"], report["host"], budget)
    t_start = clock()
    deadline = t_start + budget
    chosen = [l for l in LANES
              if (not only or l["name"] in only) and not (skip and l["name"] in skip)]
    to_run = []
    has_body = body_manners.body_present()
    for lane in chosen:
        named = lane["hold"] or (lane["body_hold"] if has_body else None)
        hold = named or ("apply-only lane: it has no non-recording form, so a dry "
                                "run does not run it" if lane["apply_only"] and not apply
                                else None)
        if hold:
            # `standing`: a registry decision (named hold), not a mode limitation, so it
            # does not turn an otherwise-complete run into a partial one -- but it stays
            # listed in every report (guard-1760: say what did not run).
            report["held"].append({"name": lane["name"], "phase": lane["phase"],
                                   "reason": hold, "standing": bool(named)})
            report["lanes"].append({"name": lane["name"], "state": "held"})
            continue
        # HONORED, not telemetry: drop only when the meter says so. The battery bounds its own
        # cost, so it asks zone-exempt: zone tight no longer drops its lanes (, the
        # module docstring). None (unreachable meter) means RUN. Scheduler thread only.
        decision = (_meter("check", runner, lane["meter_name"], zone_exempt=True)
                    if lane["meter_name"] else None)
        if decision == "drop":
            report["dropped"].append({"name": lane["name"], "phase": lane["phase"],
                                      "reason": "budget meter returned drop"})
            report["lanes"].append({"name": lane["name"], "state": "dropped"})
            continue
        to_run.append(lane)

    group_a = [l for l in to_run if l["group"] == "A"]
    # Lanes dropped over budget in the runs just before lead (most runs in a row first), then
    # the cheapest first -- cheapest by what each needs left to start (`_start_need`), the same
    # number the start test reads: a lane not reached in one run is first in line in the next.
    group_b = sorted((l for l in to_run if l["group"] == "B"),
                     key=lambda l: (-streaks.get(l["name"], 0),
                                    _start_need(l, needs.get(l["name"]))[0]))
    # RESERVED (): a flagged group B lane that has been dropped over budget since it
    # last got a slot leads the pool queue, tested against its registry `est_s` alone (no
    # measured need is passed for it below). `group_b` is already in lead order, so `reserved`
    # keeps it.
    reserved = [l for l in group_b
                if l["reserve"] and streaks.get(l["name"], 0) >= _RESERVE_AFTER]
    reserved_names = {l["name"] for l in reserved}
    queued = [l for l in group_b if l["name"] not in reserved_names]
    report["reserved"] = [l["name"] for l in reserved]

    def _record(lane, res):
        row = {"name": lane["name"], "state": res["state"]}
        if res["state"] == "over-budget":
            n = streaks.get(lane["name"], 0) + 1
            why = f"over budget ({budget}s) — not started"
            if res["left_s"] >= _MIN_START_S:
                why += f": {res['need_src']} {res['need_s']}s exceeds the {res['left_s']}s left"
            if n > 1:
                why += f"; dropped {n} runs in a row"
            report["dropped"].append({
                "name": lane["name"], "phase": lane["phase"], "reason": why,
                "consecutive": n, "need_s": res["need_s"], "need_src": res["need_src"]})
            report["lanes"].append(row)
            return
        row.update({"rc": res["rc"], "ms": res["ms"],
                    "out_bytes": len(res["out"].encode("utf-8", "replace")),
                    "err_bytes": len((res["stderr"] or "").encode("utf-8", "replace"))})
        if save_dir:
            try:
                d = Path(save_dir)
                d.mkdir(parents=True, exist_ok=True)
                (d / f"{lane['name']}.out").write_text(res["out"], encoding="utf-8")
                (d / f"{lane['name']}.err").write_text(res["stderr"] or "", encoding="utf-8")
            except OSError as exc:
                errors.append(f"save-dir: {exc}")
        verdict = _judge(lane, res)
        if verdict["kind"] == "blind":
            row["state"] = "blind"
            report["blind"].append({"name": lane["name"], "phase": lane["phase"],
                                    "reason": verdict["reason"]})
            errors.append(f"{lane['name']}: {verdict['reason']}")
            report["lanes"].append(row)
            return
        # The lane ran to completion and was read: THIS is when the execution record is
        # earned (guard-399 witness corollary) -- a blind or dropped lane did not execute.
        # The witness OUTCOME is kept, not swallowed: a failed witness is the
        # `unwitnessed execution` class the classifier names (), and it is
        # still an execution (the lane ran) -- it only lacks the meter's record of it.
        if lane["meter_name"]:
            ok, why = _witness_executed(runner, lane["meter_name"], env)
            if not ok:
                report["witness_failed"].append({"name": lane["name"], "why": why})
        report["executed"].append(lane["name"])
        row["sig"] = verdict["sig"]
        report["sigs"][lane["name"]] = verdict["sig"]
        report["lanes"].append(row)
        if verdict["detail"]:
            item = {"name": lane["name"], "phase": lane["phase"], "detail": verdict["detail"]}
            if verdict.get("excerpt"):
                item["excerpt"] = verdict["excerpt"]
            if verdict.get("fp"):
                item["fp"] = verdict["fp"]
            report["findings"].append(item)
        elif verdict["uninterpreted"]:
            report["uninterpreted"].append({"name": lane["name"], "phase": lane["phase"],
                                            "sig": verdict["sig"]})

    with _cf.ThreadPoolExecutor(max_workers=n_jobs) as pool:
        # EVERY group B lane goes into the pool BEFORE group A runs on this thread (rule 4,
        # ), so group B starts with the whole budget ahead of it and not what group A
        # left. The reserved lanes lead the queue. `measured=None`: the registry floor is their
        # whole start test, because the measured need is the figure that kept them dark and only a
        # run can refresh it. Then the rest, in lead order. They all share the same `n_jobs` slots.
        # A worker thread only runs a subprocess: `_record` (and so the meter) stays on this
        # thread, for a group B lane once group A is done.
        futures = {pool.submit(_exec_lane, l, runner, apply, deadline, clock, None): l
                   for l in reserved}
        futures.update({pool.submit(_exec_lane, l, runner, apply, deadline, clock,
                                    needs.get(l["name"])): l
                        for l in queued})
        for lane in group_a:
            _record(lane, _exec_lane(lane, runner, apply, deadline, clock,
                                     needs.get(lane["name"])))
        for fut in _cf.as_completed(futures):
            lane = futures[fut]
            try:
                res = fut.result()
            except Exception as exc:  # a crashed worker thread is a BLIND lane
                res = {"state": "ran", "rc": None, "out": "", "stderr": "",
                       "err": f"{lane['script']}: worker raised {exc}", "ms": 0}
            _record(lane, res)

    # Verify the loop by ATTEMPTED count against the registry, never by failure count: a
    # lane whose command ate the loop's stdin once left a summary that looked complete.
    seen = {r["name"] for r in report["lanes"]}
    missing = [l["name"] for l in chosen if l["name"] not in seen]
    if missing:
        errors.append("lanes with no row: " + ", ".join(missing))
        for n in missing:
            report["blind"].append({"name": n, "phase": "?", "reason": "no result recorded"})

    report["elapsed_ms"] = int((clock() - t_start) * 1000)
    # Changed-first signature diff (): the previous apply's signatures are
    # the newest earlier `deferrable-battery-end` row in the same log (file order is
    # append order for this event -- one writer, the reducer). A log with no earlier
    # row is a FIRST apply: every lane with a signature is new, and new is a change,
    # so it prints first.
    prev = recent[0] if recent else None
    if prev is not None:
        report["prev_checked_at"] = prev.get("checked_at")
    report["sig_diff"] = _sig_diff((prev or {}).get("sigs") or {}, report["sigs"])
    # guard-4093: two ORTHOGONAL fields. A held, dropped, blind or uninterpreted lane is a
    # lane we did not fully see, so each degrades completeness. Computed BEFORE the
    # persist so the end record carries the SAME verdict the report prints.
    report["completeness"] = ("partial" if (
        report["blind"] or report["dropped"] or report["uninterpreted"]
        or any(not h.get("standing") for h in report["held"])) else "complete")
    report["status"] = "findings" if report["findings"] else "clean"
    _persist_battery_end(report, env, errors)
    if errors:
        report["error"] = "lane_errors: " + "; ".join(errors)
    _emit(report, as_json)
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--json", action="store_true", help="emit one JSON object")
    p.add_argument("--apply", action="store_true",
                   help="pass the apply flag to the lanes that take one (default: dry-run). "
                        "The loop entry path uses this; manual invocation usually should not.")
    p.add_argument("--only", default="", help="comma-separated lane names to run")
    p.add_argument("--skip", default="", help="comma-separated lane names to leave out")
    p.add_argument("--budget-s", type=int, default=None,
                   help=f"wall-clock budget for the lane phase (default {_BUDGET_S})")
    p.add_argument("--jobs", type=int, default=None,
                   help=f"parallel read-only lanes (default {_JOBS})")
    p.add_argument("--save-dir", default=None,
                   help="also write each lane's raw stdout/stderr here (survey use)")
    args = p.parse_args()
    split = lambda s: {x.strip() for x in s.split(",") if x.strip()} or None
    try:
        return run(as_json=args.json, apply=args.apply, only=split(args.only),
                   skip=split(args.skip), budget_s=args.budget_s, jobs=args.jobs,
                   save_dir=args.save_dir)
    except Exception as exc:  # fail-open: the battery must never block the loop
        rep = {"checked_at": _now_iso(), "mode": "apply" if args.apply else "dry_run",
               "lanes_registered": len(LANES), "findings": [], "blind": [], "dropped": [],
               "held": [], "uninterpreted": [], "executed": [], "lanes": [],
               "witness_failed": [], "sigs": {}, "sig_diff": None,
               "completeness": "partial", "status": "clean",
               "error": f"battery_failed: {exc}"}
        _emit(rep, args.json)
        return 0


if __name__ == "__main__":
    sys.exit(main())
