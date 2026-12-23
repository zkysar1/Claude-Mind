# domain-suite-gate: trigger on this unit's own writes

Why the gate keeps only the files THIS unit's sessions wrote, how it learns
which those are, and the failure direction it chose. Traceability: g-115-9084
(filed 2026-09-05 from four independent measurements; sibling framings
g-115-8424, g-115-8468, g-115-8654, g-115-9297, g-115-9377), built 2026-10-02
(alpha); narrowed again for one session's other units by g-115-14319 (below).
Code: `own_writes`, `unit_sessions`, `edits_ledger` in
`core/scripts/domain-suite-gate.py`. Tests:
`core/scripts/tests/test_domain_suite_gate_own_writes.py`. Which record the gate
reads (`claim_record`, g-115-8424): § "Which record", tests in
`core/scripts/tests/test_domain_suite_gate_claim_record.py`.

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
outside the project root with no `rec:2` row to prove the recorder is new (g-353-13742:
the recorders now log a world-script write there, so a proven unit is attributed). Two it cannot see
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
row only when its `goal_id` equals the closing goal. On a worker that field did
not name the Body's unit: until g-378-18813 (2026-12-15)
`uncommitted-edits-record.sh` stamped the reducer's agent-wide in-flight goal
(`agent_status.<agent>.in_flight.goal_id`), fell back to this Body's
`in_flight_bodies` row, and otherwise wrote "". Since that fix it stamps the
editing session's own goal (`_executing_goal.py`), but rows written before a
box ran it keep the old stamp, and `_bash_edit_record.py` writes "" by
construction. Measured on the same box, before the fix:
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
trigger. The sessions counted are the closing process's, the current claim's,
AND the `body_sid` of every claim breadcrumb for the goal in the execution diary
(g-115-14273): the claim record's two ids name only the LAST claimant (the claim
endpoint overwrites `executed_by_sid` at every claim), so a different session
that re-claims and closes would otherwise read an earlier claimant's rows as a
peer's and skip a suite the unit had earned. The per-session timeline still
drops a claimant's rows made under ANOTHER goal, so the over-attribution face
(a long-lived session closing an unrelated goal, g-363-321 / g-393-07) is not
widened. A claim that returns rc 0 with a `write_failed` payload (guard-7060)
can leave a breadcrumb for a claim that did not land; the exposure is the
interval until the session's next claim. The g-306-572 ledger lives on another
box and was not replayed: the three shape fixtures in the tests reproduce its
shape.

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

## Which record: the live one, found by its id (g-115-8424)

The window, the own-writes grain and the claim breadcrumb all hang on one read, the goal's record. The gate read
it from the aspiration its id prefix names (`g-375-20` from `asp-375`). A goal moved to another aspiration
(g-357-31, g-353-65 B4) leaves under its old home a `superseded` pointer, a stale twin, or nothing. The daemon's
`_find_goal`, `aspirations.find_goal_in_aspirations` and `closure-evidence-gate.load_goal` all take the first copy
that is not superseded; this gate was the reader that took the prefix.

Measured 2026-11-20 on one fleet box (kernel 6.8.0-142-generic). The 13 non-clean gate runs kept in
`core/logs/domain-suite-gate/` from 2026-11-07 to 11-20 all stopped at the 1500 s bound with no verdict (decision
`error`, fail-open), and belong to seven goals. Four of them, with 9 of the 13 runs, had been moved before the run
(`rehomed_at` on the live copy: g-374-143 and g-374-705 2026-11-15T03:51:49, g-375-20 2026-11-18T07:26:29, g-358-18
2026-10-24T19:07:34; every run of those four is later). Replayed today, the old prefix read returns for g-375-20 the
`superseded` pointer (`started` 2026-10-02, no `claimed_at`: a window that opens 49 days back, 765 world scripts
touched since, 17 of them in the replaying session's edit log); for g-358-18 a stale twin (`lastAchievedAt`
2026-10-19, the live copy 2026-11-19); for g-374-143 and g-374-705 nothing under `asp-374`, so the 6 h fallback.
g-115-15053 caught g-374-143 live on 2026-11-15, when `asp-374` still held a ghost copy of it (`recurring` false,
`started` 2026-09-28, no `claimed_at`) while `asp-115` held the live record (claimed 2026-11-15T17:34:15). The by-id
query returns the live copy for all four. For the other three goals (4 runs: g-374-1053, g-376-180, g-370-11996)
neither read finds a record today, so those runs are unclassified, and an unreadable record still means the 6 h
window.

The change, `claim_record` over `_goal_copies`: ask `aspirations-query.sh --goal-field id <id> --full`, keep the
rows of the closing queue (a row that names none is kept), drop `superseded` rows, and take the first that remains,
which is the choice the daemon makes for every id-addressed write. A query that errors, exits non-zero, times out
(60 s), prints something that is not a list, or leaves no live row falls back to the old read of the prefix
aspiration; if that fails too the record is None and the caller keeps its 6 h window.

Two live copies. The first in store order wins and nothing ranks them. g-358-18 has a live copy in `asp-115` and a
stale twin in paused `asp-358` (g-115-13520, g-115-14791 own that duplicate); replayed today the first live row is
the `asp-115` copy. A different file order would hand back the twin, which is the daemon's own exposure too.

What this does not fix, so the closure of g-115-8424 does not claim it. The suite still exceeds its bound: all 13
retained runs ended INCOMPLETE, so a run that does fire is still about 25 minutes that verify nothing, and a
correct window only makes fewer closes pay it (g-115-14395 and g-115-14614 own the bound against the suite size).
A reducer's session id lives for weeks (this box's: 2026-09-28 to 2026-11-20), so `own_writes` keyed on session ids
admits everything that session wrote while a window is wide (g-115-14514). The other readers that find a goal by
its first id match are g-353-167's. The read is also the one g-115-13677 asked for on speed grounds; its timing
outcome is a Windows-box measurement and is not taken here.

Which paths trigger, the question g-115-8424 opened with: should session, scratch and test paths under
`world/scripts` leave the trigger? Measured on the same box's verdict log (`core/logs/iteration-close-stderr.log`:
1,801 gate firings, 283 of which ran the suite, each carrying its trigger list). By the classes of the files that
triggered: 182 firings held test files and other code, 75 other code only, 25 test files only, 1 other, scratch and
test, and none held a session path. Session files already cannot trigger (a non-code suffix is outside
`CODE_SUFFIXES`, and a peer's writes are dropped by `own_writes`). Excluding scratch (`_dbg_*`, `scratch`, `tmp`)
would have skipped none of the 283. Excluding test files would have skipped the 25 test-only firings (8.8%), and in
those the gate returned 4 `block` and 1 `override` verdicts (5 of 25, 20.0%; over all 283 it is 45, 15.9%): a test
file is domain code, and a unit that changed only a test is where a new red comes from. Decision: no path-class
exclusion. The trigger stays a code file this unit wrote since its claim, and the repair is the record the window
comes from (above). Classes are by path pattern, and a close that blocks and is then overridden counts twice.
The verdict rows carry no timestamp. By the month of each firing's newest touched file the 283 are 21 in August,
203 in September, 26 in October and 33 in November (touched files dated 2026-08-29 to 2026-11-19), so the sample
straddles the `own_writes` build (2026-10-02). Split there: before it 235 firings, 21 of them test-only, with 3
`block` or `override` verdicts (14.3%, against 15.3% over the 235); after it 48 firings, 4 of them test-only, with 2
(against 18.8% over the 48; this half is small). The one firing with a scratch file is in the first half, and neither
half holds a session path. The decision holds on both sides (g-115-8424).
The 69 timeouts in that log (55 at the old 900 s bound, 14 at 1500 s) all carry decision `error`, the reason
"not a verdict on this close; fail-open" and a retained run log, 13 of them a partial verdict; so a run that did not
finish is reported, and the bound is under the 1800 s a backgrounded close gets from its caller (guard-7289).

Tests: `core/scripts/tests/test_domain_suite_gate_claim_record.py` (24 cases). The live copy over the pointer in
either row order; two live copies; every way the query can fail (rc 1, rows printed after a non-zero exit, empty
output, not JSON, not a list, a timeout, an OSError) falling back to the prefix read; the query scoped to the
closing queue; a non-goal id running neither reader; both readers time-bounded; and, through `evaluate()`, a
re-homed recurring goal that closes with a noop where the same tree under the pointer runs the suite (the control).
Mutation proof by `mutation-partition-proof.sh`, 17 runs of 13 distinct single-site sabotages over 10 cases (two
sabotages are run against several cases): 17 killed, no survivor, no refused mutant, restore byte-verified (sha256
equal before and after), and every case killed by at least one mutation. The sabotages: skip the query, keep
superseded rows, last live copy wins, an uncaught timeout, the wrong prefix id, trust a non-zero exit, no list guard,
no id filter, a fallback that takes any goal, an unbounded query, no queue scope, a queue that must be named, no
goal-id guard. Fast tier: `run-scoped-suite.sh --changed core/scripts/domain-suite-gate.py` PASS, 11 files selected
(0.52% of 2,106), none unmapped, 87 s.

## A plan this box cannot finish (g-353-13680)

The relay. On a desktop box whose world sits outside the project root, a close that wrote none of the changed world
scripts still ran the suite: it planned 95 of 729 test files because 21 world scripts had changed since the claim,
reached the 1500 s bound with 2 of 13 units finished, listed 45 reds that are not in that box's baseline, and went on
with the "NOT verified" WARN (the goal's own account; its run log is on that box and was not read here). It named two
needs: (a) attribute a unit's own world-script writes without the project-root edit log, and (b) skip the suite
quickly where its units cannot run.

Reproduced at function level, at HEAD, on 2026-12-14 over a 3 h window, by calling the gate's own `touched_since`,
`own_writes` and `scope_plan` in process. 4 world scripts changed in the window. With the world inside the project
root (this box), `own_writes` returned a set of 0, nothing triggered, and the verdict is noop. With the project root
pointed where the world is not under it, which is the desktop's shape (simulated), `own_writes` returned `None` ("the
world's scripts sit outside the project root, where the edit log records nothing"), all 4 triggered, and the plan was
79 of 787 test files, which runs up to the bound. The cause the relay named holds. The desktop's own run was not
repeated.

Two measurements chose what to build. First, the floor: with nothing triggering, the scoped plan is still 73 of 787
files, because the tests that sweep the live tree are always in it. Attribution alone cannot make a close that wrote
one script cheap on a box that cannot finish those, so (a) is not the whole fix and (b) is what removes the repeated
cost. Second, the recorder: the edit log has two writers, `uncommitted-edits-record.sh` and the daemon's fast path
(`_tree_sync_check_post_tool` in `mind_api/src/endpoints/hooks_eval.py`), held byte-equal by
`test_hook_eval_tree_sync_check.py`. Both end the hook without a row for a path outside the project root, by design
("iteration-commit only operates in PROJECT_ROOT"). The own-cloud manifest keeps `{mtime, md5}` per file and no
writer. So on an outside-root box nothing records who wrote a world script, and (a) is a change to both writers plus a
proof that the recorder live for the unit has it: a daemon that predates the change would log nothing and the gate
would read "wrote nothing", a skip on an absence (rb-12529). That is not gate-local and cannot be proved from a box
whose world is inside the root. It is g-353-13742.

As built (recovered 2026-12-15 by the reducer from the one worker Body clone that held it uncommitted): both writers
record a write under the resolved world's scripts dir, when that dir sits outside the project root, as a row with an
absolute `file`, `"world_script":true` and `"rec":2`; every other row now carries `"rec":2` too. `own_writes` answers a
narrowed set only when a `rec:2` row of one of the unit's own sessions proves the recorder was new (a neutral
framework-file row counts, since a session that logged it would have logged a world script too); with none, the wide
trigger stands. Verified here by fixtures that simulate the outside-root shape (the Windows-only tests skip on this
box); the desktop shape itself is not yet measured.

What was built: the gate remembers a plan it could not finish. A run that reaches the bound (`rc is None`) with output
that names a plan leaves a note in `core/logs/domain-suite-gate/no-verdict.json`: when, scoped or whole, the plan's
size in test files, units planned and finished, units failed and how many of those are not in the baseline, and the
bound it had. The newest 4 are kept. The file sits beside the retained run logs, git-ignored and never synced, because
a note describes the box that wrote it; a test that runs the gate points `DOMAIN_SUITE_LOG_DIR` at tmp before
importing it. A run that answers (any rc except a timeout, 3 and 4) deletes the file.

Before a close starts the suite, and before `--pre-suite-exit` returns, `known_unfinishable` asks whether the newest 2
notes of this kind of plan each project THIS plan to 2 bounds or more, and the newest is under 72 h old. A note
projects `bound x planned / max(finished, 1)` seconds; a scoped plan's is scaled by its size over the note's, the one
fact known about two plans of one world, and a whole plan is judged by whole notes only, a scoped one by scoped notes
only. 2 bounds is the line: a run that did 11 of 13 units projects 1.1 and the next may finish, one that did 2 of 13
projects 6.5. When the answer is yes the close does not start the suite: decision `error`, rc 0, fail-open, the answer
a timeout gets, with a WARN that opens with the same words ("the domain suite was NOT verified") and then gives the
pace of the notes, the newest run's reds and its retained log (the timeout does not undo the units it finished red),
the time of the next probe and `DOMAIN_SUITE_SKIP_UNFINISHABLE=0`, which starts the suite whatever the notes say. The
answer comes ahead of `--pre-suite-exit`'s return because `iteration-close.sh` reads that call's rc 0 as the close's
whole, logged verdict: the WARN prints once and the second call is skipped. Every doubt (no file, an unreadable or
short one, a field that is not a number, a stamp that does not parse, a plan size of 0, a note of the other kind)
answers "run it", which is what the gate did before the notes existed.

Why history and not an absence. rb-12529: skipping on the absence of a record is forbidden, because a blind recorder
and a unit that wrote nothing read the same. A note is positive evidence: this box ran this kind of plan and the
runner printed how many units it finished before the bound. What the gate says when it skips is what it said for the
timeout it avoids, so no verdict is made up in either direction, neither a pass nor a refusal. The probe is the way
back: the first close after 72 h runs the suite, a run that ends in a verdict deletes the notes, and one that times
out again adds a note and the cycle repeats. What this caps is two bounds per 72 h on a box that cannot finish; it
does not remove those two, and it does nothing for the 45 reds (g-378-18114).

Siblings. g-378-18114's gate outcome ("certify a narrowed set inside its bound, or declare itself uncertifiable on
that box before spending the bound") is met on its second branch once two runs have timed out; its narrowing branch is
(a), g-353-13742. g-378-17727 (a world script written through Bash reads as a peer's), g-378-17770 and g-115-14273
(attribution across claims) are in-root gaps that this unit leaves as they are.

Tests: `core/scripts/tests/test_domain_suite_gate_no_verdict.py` (45 cases). Through `evaluate()`: two bound-hitting
runs far from done stop the third from starting, with the WARN, the telemetry extra and the baseline untouched; a
verdict deletes the notes and a pytest fault (rc 3, 4) does not; `--pre-suite-exit` answers 0 with a logged verdict
when armed and 4 when not; a run the runner did not scope is noted as the whole run it was; a run whose output names
no plan leaves no note; a whole close is judged by whole notes; the WARN carries the reds and the log. The rule
directly: a single note never arms, the newest two decide, the 2-bound line at 6 and 7 of 13 units, the note's own
bound against this close's, the 72 h edge to the second, plan size, kind, unreadable and half-readable notes, the
switch, the 4 kept, no temp file left. Mutation proof by `mutation-partition-proof.sh`, then `mutation-proof-test.sh
--junit-xml` per mutant: 30 single-site sabotages (27 string, 3 sed range) over 29 cases, 30 killed, no survivor,
every kill attributed to 1 to 8 of the 45 cases, restore byte-verified (sha256 equal before and after). Three string
sabotages were first refused because their replacement `pass` already occurs in the file; they were re-run with unique
text.

One existing test ran a real suite without redirecting `DOMAIN_SUITE_LOG_DIR`: a probe that planted a live notes file
showed `test_domain_suite_gate_world_core_ref.py` deleted it (the other 19 files the fast tier selects did not), so it
now has an autouse fixture, and the same probe reads the file surviving. Fast tier: `run-scoped-suite.sh --changed
core/scripts/domain-suite-gate.py` PASS, 20 files selected (0.81% of 2,480), none unmapped, 82 s. The 13 gate-related
test files together: 343 tests, 342 passed, 1 skipped.

The real entry point answers as designed. Run against a scratch world outside the project root (the desktop's shape, the
shared firing log stubbed), `main --pre-suite-exit` with no notes reports that the suite would run, "not narrowed to this
unit's own writes: the world's scripts sit outside the project root", rc 4. With two notes of 2 of 13 units finished at
the 1500 s bound it does not start: decision `error`, rc 0, the WARN, and the probe time 72 h after the newest note. With
the same notes and `DOMAIN_SUITE_SKIP_UNFINISHABLE=0` it reports that the suite would run, rc 4. The probe also found a
clumsy sentence in the WARN ("runs of scoped to 1 of 1 test files"); it now reads "runs of a plan like this one (...)", the
headline test pins it, and putting the old wording back turns that test red (1 red test, restore byte-verified).

## What this does not change

The suite still covers the whole tree, so a peer's red can refuse an own-change
close. `--override-domain-suite` still excuses a red verdict and does not stop
the run. The 900 s bound, the baseline ratchet and the credential tripwire are
untouched. An own write inside the window, including one made in the minute
before the claim or under an earlier claim of the same goal, still runs the suite. A plan that is started is judged exactly
as before: the no-verdict notes only decide whether a close starts one, and a close that does not is the same fail-open a
timeout is.
