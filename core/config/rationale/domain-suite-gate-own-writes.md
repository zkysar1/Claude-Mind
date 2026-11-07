# domain-suite-gate: trigger on this unit's own writes

Why the gate keeps only the files THIS unit's sessions wrote, how it learns
which those are, and the failure direction it chose. Traceability: g-115-9084
(filed 2026-09-05 from four independent measurements; sibling framings
g-115-8424, g-115-8468, g-115-8654, g-115-9297, g-115-9377), built 2026-10-02
(alpha); narrowed again for one session's other units by g-115-14319 (below).
Code: `own_writes`, `unit_sessions`, `edits_ledger` in
`core/scripts/domain-suite-gate.py`. Tests:
`core/scripts/tests/test_domain_suite_gate_own_writes.py`.

## The defect

`touched_since()` walks the whole `$WORLD_PATH/scripts` tree and returns every
code file whose mtime is at or after `claimed_at` minus 60 s. That tree is
shared and fleet-synced, so the predicate answers "did anyone on the fleet touch
this area", not "did this goal" (guard-6881). Each firing then runs the full
domain suite, bounded at 900 s.

Measured (bravo and zeta, 2026-09-30, rb-12528 and rb-12529): 91 of 105 firings
on one box and 91 of 97 on another touched no file the closing agent wrote,
pooled 182 of 202 (0.901, an upper bound). On the first box 60 of 213 firings
hit the 900 s ceiling and failed open, 51 of them partner-only. Since the suite
grew past the bound it buys nothing: on one box a plan of 113-119 units ended
with a verdict in 0 of 41 runs, and every run since 2026-10-01 was INCOMPLETE.
So a peer-triggered run was pure latency, about 15 minutes per close.

## Why the window alone was not the fix

The 6 h fallback fires when `claimed_at` is unreadable, which happens when a
terminal status lands before the gate (the claim triple is popped) and for
agent-queue goals, which never claim. But a tighter, truer claim time does not
help: a peer landing inside the window still counts (guard-6881's inversion).
Both directions are needed, so the trigger is intersected with the goal's own
writes whatever window it uses.

## The writer record already existed

The changelog cannot attribute tool writes (they do not pass through
`_fileops`). The record that does is the per-agent edit log
`agents/<agent>/session/uncommitted-edits.jsonl`: `uncommitted-edits-record.sh`,
chained from `tree-sync-check.sh` on every Write/Edit/MultiEdit, appends one row
(`file` relative to the project root, `mtime` in epoch seconds, `edit_ts`,
`goal_id`, `sid`). World scripts are in it because the world dir sits under the
project root and the recorder's `world/` skip matches only the virtual prefix.
The gate reads the log, keeps rows whose `sid` is one of this unit's sessions
(the closing process's `MIND_SID`, plus the claim's `claimed_by_sid` and
`executed_by_sid`) and whose `mtime` is inside the window, and intersects that
set with `touched_since()`. Nothing new is recorded.

Coverage, measured 2026-10-02 on a fleet box (one box, one session, its whole
transcript): 230 successful Write/Edit/MultiEdit calls targeted `world/scripts`
across 26 files, and the log held exactly 230 rows for that session on those
files, none missing and none extra, per-file counts equal.

## What it cannot see, and the direction chosen

The skip needs positive evidence that the changed files came from elsewhere
(rb-12529). Three blind spots the gate can see keep the wide trigger and say why
on the run line: no session id, no log (or an unreadable one), and a world
outside the project root, where the recorder drops every path. Two it cannot see
read as a peer's file: a write made through Bash instead of a Write/Edit tool,
and a write made on another box. The first was measured in the same
transcript: of 15,675 Bash calls none redirected, teed or `sed -i`'d into
`world/scripts`, and of 175 `cp`/`mv` lines with a parsed destination none
targeted it (13 lines would not parse). Guard-1052 adds that a Bash-authored
write to a governed file does not reach the store on an own-cloud box at all.

This is a CHOICE, not an oversight: the gate skips on absence from the log for
those two channels, because the alternative is a 15-minute run on every peer
landing that verifies nothing at today's suite size. The skip line says so, so
the reader can run the suite when the unit did write a domain script that way.
What would change it: a recorder for Bash-mediated world writes (the blind spot
closes), or a suite that fits the bound again (the verdict is then worth more
and the direction should be revisited).

The coverage pin rb-12529 asked for is a test, not a comment: the real recorder
is fed a world-script write payload and the gate must attribute the row it
produces. A recorder "fixed" to match its own header, which says world paths are
skipped, would drop those rows and fail the gate open for every own write; that
test fails first.

## Goal attribution: one session runs many units (g-115-14319)

A session is the wrong grain for a worker. One Body runs unit after unit under
one SID, so a window that opens before the current claim holds that session's
rows for OTHER units, and the intersection above charges them to the closing
goal. Three shapes open such a window, each measured on a close that paid the
suite for work it never wrote: a recurring goal released since its last
achievement (g-115-14290 narrowed the rest of the recurring case and left this
one wide on purpose, since an earlier claim of the same occurrence may have made
the edits), a non-recurring goal with nine earlier releases whose window opened
at its first start (g-306-572), and an earlier unit of the same session
(g-115-13259). Measured on one fleet box (kernel 6.8.0-142-generic, 2026-11-06,
session 6a98a167): the session's 1,557 edit-log rows hold 208 under
`.mind-data/world/scripts/` over 23 files, and a unit that wrote none of them,
closed then, was charged all 23. That is g-115-105's close, which paid 22 min
37 s.

**Why the log's own goal stamp cannot be the key.** The goal asked to count a
row only when its `goal_id` equals the closing goal. On a worker that field does
not name the Body's unit: `uncommitted-edits-record.sh` stamps the reducer's
agent-wide in-flight goal (`agent_status.<agent>.in_flight.goal_id`), falls back
to this Body's `in_flight_bodies` row, and otherwise writes "";
`_bash_edit_record.py` writes "" by construction. Measured on the same box:
1,070 of 166,713 rows are stamped (0.64%), and under the world scripts 161 of
607 (26.5%), so 73.5% of the rows this gate reads carry no goal at all (the
goal's own figure was 48 of 108 rows in the g-306-572 ledger). The session's 372
stamped rows agree with its own claim timeline in 0 of 372. Excluding rows
stamped for another goal still charged 14 of the 23 files, and bracketing an
unstamped row between two stamps of one other goal reached 13 of 136 rows (the
gaps run about 8.5 h). The first build counted a pre-claim row only when it
carried the closing goal's stamp; it dropped the very row g-115-14172 exists to
keep, an edit made under an earlier claim of the SAME goal, and 7 tests in
`test_domain_suite_gate_window_anchor.py` went red. A stamp drops nothing here.

**The key used is the session's claim record.** `aspirations-claim.sh` leaves a
breadcrumb in the execution diary at every successful claim, agent-queue claims
included (`claim-time liveness breadcrumb for <goal>`, with `timestamp` and the
claimant's `body_sid`; `stranded-claim-sweep.py` reads the same marker). The
goal a session was on at time t is the goal of its latest claim at or before t,
and the gate reads at t + 60 s because the breadcrumb lags the claim (8 s on the
claim measured). Writer set (guard-2404): the claim wrapper is the only claim
writer (guard-6268), and each of the 84 goals this session completed since its
first `body_sid` breadcrumb (2026-10-30T14:46:46) has one.

A row made before the current claim (less the 60 s slack) is dropped ONLY on
that positive evidence: the session's own timeline puts it on another goal.
Everything else counts: a row since the claim, a row made under an earlier claim
of the closing goal (g-115-14172 holds), a row stamped with the closing goal, a
row older than the session's first breadcrumb, a session with no timeline (a
reducer's breadcrumbs carry no `body_sid`), and every row when the diary is
missing, unreadable or garbage. A call without `goal_id` and `claim_start` (an
explicit `--since`, or a claim record that cannot be read) keeps the earlier
behaviour. The failure direction is the one chosen above: a blind spot runs the
suite.

Replayed with the shipped function over that box's real edit log and diary: the
unrestricted call reads 23 files; a unit that wrote nothing, claimed now, reads
0; g-115-105, closed against its last claim, reads 0; g-115-14319 reads 0. The
positive control on the same data: g-370-92, whose claims did write world
scripts, still reads 6 files (`_web_funnel.py`, `dev-lane-probe.*` and their
tests). Through the gate's own `evaluate(pre_suite_exit=True)` on that edit log,
a unit that wrote no domain script, claimed a minute ago in a window opened on
2026-10-30, answers rc 4 ("would run: 23 domain script(s)") at 58ade635c5 and
rc 0 with a noop verdict after.

Limits, so a skip is read for what it is. A unit that writes a domain script
BEFORE it claims its goal (the mistake rb-11952 describes) is read as the
previous unit's. A session whose breadcrumbs carry no `body_sid` keeps the wide
trigger. The sessions counted are still the closing process's and the current
claim's, so an earlier claimant's edits are missed (g-115-14273 is that opposite
error). A claim that returns rc 0 with a `write_failed` payload (guard-7060) can
leave a breadcrumb for a claim that did not land; the exposure is the interval
until the session's next claim. The g-306-572 ledger lives on another box and
was not replayed: the three shape fixtures in the tests reproduce its shape.

What re-verifies the claim record, and what does not (guard-6244). The skip
rests on one premise: every successful claim by a Body leaves a breadcrumb with
its `body_sid`. Re-verified on every test run by a static pin that the gate's
marker is in `aspirations-claim.sh`; and once, at build time, against two
writers. The Body's own completed-goal list: all 84 goals since 2026-10-30T14:46:46
have a breadcrumb. The goal store: of the goals it names this session as
`executed_by_sid` (39, 34 in that period) or `completed_by_sid` (30, 28 in it),
every one in the period has a breadcrumb. Nothing re-measures completeness on a
cadence. A silent regression of the breadcrumb writer, or of the `body_sid`
stamp `execution-diary.py` adds from the caller's `MIND_SID`, moves the gate
toward a wrong SKIP for edits made under an EARLIER claim of the same goal (the
g-115-14172 shape), because the timeline would then put those rows on the
previous claim's goal; rows since the current claim still count. Today 37 of the
1,154 breadcrumbs on the measured box carry no `body_sid` key at all (the
script stamps it only for a worker Body; none of the 37 is after 2026-11-02),
which is why a session with no timeline keeps the wide trigger. A recurring
completeness audit was relayed with this unit's captures.

Tests: section 4 of `test_domain_suite_gate_own_writes.py` (31 cases) covers
`own_writes` against a timeline, each degraded diary, and the three shapes
through `evaluate()` and through the gate's own entry point,
`--goal <id> --pre-suite-exit` (rc 0 and a noop for a unit that wrote no domain
script, rc 4 for the same shape plus one row of the goal's own), with a control
each. Seven two-way mutation proofs over the first 25 cases (baseline green,
sabotage red, restore byte-verified, green) each turn a different test red:
removing the drop (13 red), dropping even the goal's own earlier claim (6),
reading a row older than the first breadcrumb as that breadcrumb's goal (1), the
`body_sid` type guard (1), the forward slack (1), the closing-goal stamp (1), and
the since-the-claim guard (1). Two more over the entry-point cases: removing the
drop turns the 3 noop probes red, dropping the goal's own earlier claim turns 2
of the 3 controls red.

## What this does not change

The suite still covers the whole tree, so a peer's red can refuse an own-change
close. `--override-domain-suite` still excuses a red verdict and does not stop
the run. The 900 s bound, the baseline ratchet and the credential tripwire are
untouched. An own write inside the window, including one made in the minute
before the claim or under an earlier claim of the same goal, still runs the suite.
